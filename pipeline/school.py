# -*- coding: utf-8 -*-
"""國中小學區（五地）：各縣市教育局的學區一覽表 → 「區＋里＋鄰 → 學校」。

來源（一年一版；檔案放 --src 的 school/，設定在 config/school.json）：
  桃園市 13 區 PDF、臺北市 CSV、新北市 PDF、新竹市 CSV、新竹縣（國中 PDF、國小 JSON）、臺南市 PDF。
各縣市寫法不同：「福林，大樹（1-4、6-15）」「光華(除1-11鄰)」「◎長德（1-5）」「竹東里3至7鄰為…共同學區」「中和區各里」。
用同一個掃描器讀：**里名以門牌檔的里當字典**，字典裡沒有的字不會被當成里，會留在 unread 清單。

規則（輸出）：[鄰範圍, 學校索引, 類型, 註]
  鄰範圍：0＝全里；[[1,4],[6,15]]＝這些鄰；類型：0 基本學區、1 共同／自由學區（家長可選，條件看公告）；
  註：同一鄰只有部分門牌適用（例「日光路121號-169號(單號)除外」）→ 原文照放，由人判斷，不硬判成哪一所。
學區只是分發依據：實際入學還看設籍先後、是否額滿，一律以學校與教育局公告為準。
"""
import csv
import json
import re
from pathlib import Path

from .doors import CITIES, decode, vkey

BASIC, COMMON = 0, 1
_FWD = str.maketrans({**{chr(0xFF10 + i): str(i) for i in range(10)}, **dict.fromkeys("（﹙〈〔﹝[［〈‹", "("), **dict.fromkeys("）﹚〉〕﹞]］〉›", ")"),
                      **dict.fromkeys("－─–—‐‑−", "-"), **dict.fromkeys("～∼", "~"),
                      **{chr(c): "(" for c in (0x3008, 0x2329, 0x27E8, 0xFF1C, 0x3C, 0xFF5B, 0x7B)}, **{chr(c): ")" for c in (0x3009, 0x232A, 0x27E9, 0xFF1E, 0x3E, 0xFF5D, 0x7D)}, "　": " ", ",": "，", ";": "；", ":": "："})
DELIM = "，、。；,;.．· "
_CN = "一二三四五六七八九十"


# 原表少括號、省略寫法等個別處（逐字核對過原文；改版後對不到就會出現在 unread）
TEXT_FIX = [("21-25鄰、中誠里5鄰)", "21-25鄰)、中誠里(5鄰)"), ("和平里1-14鄰)", "和平里(1-14鄰)"), ("和平里15-21鄰)", "和平里(15-21鄰)"),
            ("更寮里中興路三段所屬", "更寮里(中興路三段所屬)"), ("中正里正義街", "中正里(正義街)"), ("大明、大仁等里", "大明里、大仁里"),
            ("(博愛國小)、11鄰(東區大同國小)", "(博愛國小)、大同里11鄰(東區大同國小)"),
            ("樹林高中國中部、土城區中正國中與清水高中國中部基本學區各里", "樹林高中國中部基本學區各里、土城區中正國中基本學區各里、土城區清水高中國中部基本學區各里"),
            ("湖口鄉桃園市楊梅區", "桃園市楊梅區"), ("【桃園市立富岡國中及楊梅國中、湖口國中共同學區】", "【共同學區】")]


def clean(s):
    """去掉換行空白、全形轉半形；行首的「一、」編號換成分號。"""
    s = str(s or "").translate(_FWD)
    s = re.sub(r"(?m)^\s*[%s]{1,3}\s*、\s*" % _CN, "；", s)
    s = re.sub(r"\s+", "", s)
    for a, b in TEXT_FIX:
        s = s.replace(a, b)
    return s


def seg_ranges(text):
    """「1-4、6至15鄰、17【日光路…】、5鄰新興街84-90號雙號除外」→ (ranges, [(鄰範圍, 註)], 剩下看不懂的)。"""
    held = []

    def hold(m):
        held.append(m.group(0))
        return "\x00%d\x01" % (len(held) - 1)
    t = re.sub(r"【[^】]*】|\([^()]*\)", hold, text)
    back = lambda x: re.sub("\x00(\\d+)\x01", lambda m: held[int(m.group(1))], x)
    rng, partial, rest = [], [], []
    m = re.match(r"([^\d、]*路[^\d、]*部分)(?=\d)", t)
    if m:
        r, p, rest = seg_ranges(back(t[m.end():]))
        return [], [(r, m.group(1))] + p, rest
    for seg in re.split(r"[、,，；;]", t):
        seg = seg.strip("。")
        if not seg:
            continue
        m = re.fullmatch(r"部分(\d+)(?:-(\d+))?鄰?", seg)
        if m:
            partial.append(([[int(m.group(1)), int(m.group(2) or m.group(1))]], "部分"))
            continue
        m = re.match(r"第?(\d+)鄰?(?:[-~至到]第?(\d+))?鄰?(.*)$", seg)
        if m and not re.match(r"[號巷弄樓之]|段", m.group(3)):
            a, b = int(m.group(1)), int(m.group(2) or m.group(1))
            tail = m.group(3)
            if b < a:
                a, b = b, a
            if not tail or re.match(r"(?:調整)?(?:為|與|屬).*", tail) or re.fullmatch(r"等?(?:里|村)?", tail):
                rng.append([a, b])
            else:
                partial.append(([[a, b]], back(tail).strip("【】()")))
        elif partial and re.search(r"[路街巷弄號戶樓]|除外", seg):
            partial[-1] = (partial[-1][0], partial[-1][1] + "、" + back(seg).strip("【】()"))
        elif rng and seg.startswith("以") and "分界" in seg:      # 「14-16、19鄰，以中正東路為分界…」：前面那些鄰都只有一側
            partial.append((rng[:], back(seg)))
            rng = []
        elif rng and re.search(r"[路街巷弄號戶樓側]", seg):        # 「8、中正路高架橋至…除外】」：只有前一個鄰
            partial.append(([rng.pop()], back(seg).strip("【】()")))
        elif seg:
            rest.append(back(seg))
    return rng, partial, rest


_FOREIGN = re.compile(r"(臺北市|桃園市|新北市|基隆市|新竹縣|新竹市|嘉義縣|苗栗縣|高雄市|宜蘭縣)([\u4e00-\u9fff]{1,3}[區鄉鎮市])")


class Scanner:
    """一個縣市的里名字典＋掃描。"""

    def __init__(self, villages):
        # villages：{區: {里全名: 筆數}}
        self.v = {d: {vkey(n)[:-1] if n[-1:] in "里村" else vkey(n): n for n in vs} for d, vs in villages.items()}
        self.dists = sorted(self.v, key=len, reverse=True)

    def district_at(self, t, i):
        for d in self.dists:
            stem = d[:-1]
            for form in (d + "：", d + ":", d, stem + "：", stem + ":"):
                if t.startswith(form, i):
                    if form == d and not self._village_ahead(t, i + len(form), d):
                        continue
                    return d, i + len(form)
        return None, i

    def _village_ahead(self, t, i, d):
        return t.startswith(("各里", "各村", "全區", "全部"), i) or self.village_at(t, i, d)[0] is not None

    def village_at(self, t, i, d):
        best = None
        for stem, full in self.v.get(d, {}).items():
            if t.startswith(stem, i) and (best is None or len(stem) > len(best[0])):
                best = (stem, full)
        if not best:
            return None, i
        j = i + len(best[0])
        if t[j:j + 1] in ("里", "村"):
            return best[1], j + 1
        if re.match(r"(?:%s):?：" % "|".join(x[:-1] + "[區鄉鎮市]?" for x in self.dists), t[j:]):   # 漏了分隔：「衛國北區：東興」
            return best[1], j
        # 後面要是里的結尾：分隔、括號、數字、說明字；否則可能只是別的詞的開頭
        if j < len(t) and t[j] not in DELIM + "()【】◎第為與屬除之及等和" and not t[j].isdigit():
            return None, i
        return best[1], j

    def scan(self, text, district, kind=BASIC):
        """一段學區文字 → (rules, unread)。rules：[(區, 里, 範圍或 0, 類型, 註)]；特殊里：'*'＝整區。"""
        t = vkey(clean(text))
        rules, unread, i, d, free = [], [], 0, district, False
        while i < len(t):
            c = t[i]
            if c in DELIM:
                if c in "；;":
                    d = district if kind == COMMON and ("區" in str(district)) and not self._sticky else d
                i += 1
                continue
            if c in "◎⊙○":
                free, i = True, i + 1
                continue
            m = _FOREIGN.match(t, i)
            if m:                                    # 別縣市的里：「桃園市八德區大發里」
                i, city_d, vill = m.end(), m.group(1) + m.group(2), None
                while i < len(t) and t[i] not in "；":
                    n = re.match(r"：?([\u4e00-\u9fff]{1,4}?[里村])", t[i:])
                    if n:
                        i = self._spec(t, i + n.end(), city_d, n.group(1), COMMON if free else kind, rules, unread)
                    elif t[i] in "([【":
                        i = self._close(t, i)
                    elif t[i] in "、，。":
                        i += 1
                        if _FOREIGN.match(t, i) or self.district_at(t, i)[0] or t[i:i + 1] == "◎":
                            break
                    else:
                        unread.append(t[i:i + 12])
                        i += 1
                        while i < len(t) and t[i] not in "；、，。":
                            i += 1
                free = False
                continue
            m = re.match(r"(?:本區|全區)(?:轄區|各里)?|各[里村]|[\u4e00-\u9fff]{2,3}[鄉鎮市]各村", t[i:])
            if m and d:
                rules.append((d, "*", 0, COMMON if free else kind, ""))
                i, free = i + m.end(), False
                continue
            nd, j = self.district_at(t, i)
            if nd:
                d, i = nd, j
                m = re.match(r"(?:各里|各村|全區|全部)", t[i:])
                if m:
                    rules.append((d, "*", 0, COMMON if free else kind, ""))
                    i += m.end()
                    free = False
                    d = district if not self._sticky else d
                continue
            v, j = self.village_at(t, i, d)
            vd = d
            if v is None:
                hits = [(x, *self.village_at(t, i, x)) for x in self.dists if x != d]
                hits = [h for h in hits if h[1]]
                if len(hits) == 1 and len(hits[0][1]) >= 3 and (district is None or t[hits[0][2] - 1] in "里村"):
                    vd, v, j = hits[0]
            if v is None:
                m = re.match(r"(?:等里|等村|等|及|和|以及|之|里|村)", t[i:])
                if m:
                    i += m.end()
                    continue
                if c in "([【":   # 對里沒有影響的括號（例：(板橋國中、新埔國中自由學區)）
                    i = self._close(t, i)
                    continue
                m = re.match(r"[^，、。；,;()【】◎]+", t[i:])
                w = m.group(0) if m else c
                unread.append(w)
                i += max(1, len(w))
                free = False
                continue
            k = COMMON if free else kind
            free = False
            i = (self._sentence if self._whole_minus else self._spec)(t, j, vd, v, k, rules, unread)
        return rules, unread

    _sticky = False   # 臺南：「東區：…」寫一次，後面的里都屬於那一區

    @staticmethod
    def _close(t, i):
        pair = {"(": ")", "[": "]", "【": "】"}
        stack = []
        while i < len(t):
            if t[i] in pair:
                stack.append(pair[t[i]])
            elif stack and t[i] == stack[-1]:
                stack.pop()
                if not stack:
                    return i + 1
            i += 1
        return i

    def _spec(self, t, i, d, v, kind, rules, unread):
        n = len(rules)
        i = self._spec1(t, i, d, v, kind, rules, unread)
        m = re.match(r"自由學區|共同學區", t[i:])
        if m:
            i += m.end()
        m = re.match(r"有兄[^。；]*。?", t[i:])       # 「六合里（1-10鄰）有兄姊在修德國小就讀者，可選擇…」
        if m:
            rules[n:] = [(a, b, r, COMMON, m.group(0)) for a, b, r, _, _ in rules[n:]]
            i += m.end()
        return i

    def _spec1(self, t, i, d, v, kind, rules, unread):
        """里名後面的鄰範圍（括號或直接接數字）、共同學區說明。"""
        inline = ""
        m = re.match(r"(?:第?\d+(?:[-~至到]第?\d+)?鄰?(?:[、,]?(?=\d)|(?=[^\d]|$)))+", t[i:])
        if m and not re.match(r"[號巷弄]", t[i + m.end():i + m.end() + 1]):
            inline = m.group(0)
            i += m.end()
        groups = []
        while t[i:i + 1] in ("(", "【", "["):
            j = self._close(t, i)
            groups.append(t[i + 1:j - 1])
            i = j
        tail = re.match(r"(?:部分區域)?(?:\([^()]*(?:\([^()]*\)[^()]*)*\))?(?:調整)?(?:為|與|屬)[^。；]*?學區", t[i:])
        if tail:
            i += tail.end()
            kind = COMMON
        elif t.startswith("部分區域", i):
            j = i + 4
            if t[j:j + 1] == "(":
                j = self._close(t, j)
            m = re.match(r"屬[^。；]*?學區", t[j:])
            note = t[i:j]
            i = j + (m.end() if m else 0)
            r, _, _ = seg_ranges(inline)
            rules.append((d, v, r or 0, COMMON if m else kind, note))
            return i
        elif re.match(r"除外", t[i:]):
            groups.append("除外")
            i += 2
        if inline:
            r, p, rest = seg_ranges(inline)
            note = next((g for g in groups if re.search(r"[路街巷弄號]", g)), "")
            com = [g for g in groups if re.search(r"共同|自由", g)]
            rules.append((d, v, r, COMMON if com and not re.search(r"\d", com[0]) else kind, note))
            for g in com:
                if re.search(r"\d", g):
                    self._common_inside(g, d, v, kind, rules, r)
            return i
        if not groups:
            rules.append((d, v, 0, kind, ""))
            return i
        g = groups[0]
        if not re.search(r"\d", re.sub(r"[%s]" % _CN, "", g)):   # 沒有數字：全里、共同學區說明、路名說明
            if re.search(r"[路街巷號]", g):
                rules.append((d, v, 0, kind, g + ("除外" if "除外" in groups else "")))
            else:
                rules.append((d, v, 0, COMMON if re.search(r"共同|自由", g) else kind, ""))
            return i
        if re.search(r"共同學區|自由學區", g):
            self._common_inside(g, d, v, kind, rules, None)
            return i
        ex = re.match(r"除(.*?)外?$", g) or re.match(r"(.*?鄰)除外$", g)
        if ex and not re.search(r"[路街巷號]", g):
            r, p, rest = seg_ranges(ex.group(1).replace("除", ""))
            rules.append((d, v, ("x", r), kind, ""))
            unread += rest
            return i
        r, p, rest = seg_ranges(g)
        if r:
            rules.append((d, v, r, kind, ""))
        for pr, note in p:
            rules.append((d, v, pr, kind, note))
        if not r and not p:
            rules.append((d, v, 0, kind, g))
        elif rest:
            unread += rest
        return i

    def _sentence(self, t, i, d, v, kind, rules, unread):
        """新竹縣：「中正里1至15鄰。」「鳳山村1至11鄰【2鄰、4至5鄰為…共同學區】。」一個里講到句號為止。"""
        j, dep = i, 0
        while j < len(t) and not (t[j] == "。" and dep == 0):
            dep += (t[j] in "(【") - (t[j] in ")】")
            j += 1
        body = t[i:j]
        if re.match(r"\(全[里村]\)[^【]", body):        # 漏了句號：「(全里)文化里2鄰」
            rules.append((d, v, 0, kind, ""))
            return i + 4
        m = re.match(r"\((.*)屬[^()]*(?:國中|國小)\)$", body)
        if m:                                       # 「瑞興村(10鄰、12鄰屬新豐國小)」：那些鄰不在這所
            r, p, _ = seg_ranges(m.group(1))
            rules.append((d, v, ("x", r), kind, ""))
            for pr, nt in p:
                rules.append((d, v, pr, kind, nt + "不在此學區"))
            return j
        if re.match(r"\([^()]*[路街][^()]*\)$", body) and not re.search(r"\d", body):
            rules.append((d, v, 0, kind, body.strip("()")))
            return j
        br = "；".join(re.findall(r"【([^】]*)】", body))
        main = re.sub(r"【[^】]*】", "", body)
        main = re.sub(r"^\(全[里村]\)$|^全[里村]$|^各[里村]$", "", main).strip("，、")
        if re.search(r"共同學區", main):
            m = re.match(r"((?:第?\d+鄰?(?:[-~至到]第?\d+)?鄰?[、，]?)+)(部分區域)?", main)
            r = seg_ranges(m.group(1))[0] if m else 0
            rules.append((d, v, r or 0, COMMON, main[m.end():][:160] if m and m.group(2) else ""))
            return j
        r, p, rest = seg_ranges(main) if re.search(r"\d", main) else ([], [], [main] if main else [])
        outer = r or (None if not p else [])
        if br and "共同" in br and not re.search(r"\d", br):
            rules.append((d, v, r or 0, COMMON, ""))
        elif br and "共同" in br:
            if outer:
                rules.append((d, v, outer, kind, ""))
            self._common_inside(br, d, v, kind, rules, outer)
        elif r or not p:
            rules.append((d, v, r or 0, kind, br if re.search(r"[路街巷號]", br) else ""))
        for pr, nt in p:
            rules.append((d, v, pr, kind, nt))
        unread += [x for x in rest if x not in ("(全里)", "(全村)")]
        return j

    def _common_inside(self, g, d, v, kind, rules, outer):
        """「1、2鄰為建華、育賢共同學區」「7至10鄰為…三校共同學區」（可能有好幾段）：那些鄰是共同學區；整里寫法（全里【某幾鄰共同】）其餘是基本。"""
        com = []
        for part in re.split(r"(?<=學區)|；", g):
            m = re.match(r"[^\d]*((?:第?\d+(?:[-~至到]\d+)?鄰?[、,]?)+)", part)
            if m and re.search(r"共同|自由", part):
                r, _, _ = seg_ranges(m.group(1))
                com += r
        if not com:
            rules.append((d, v, outer or 0, COMMON, ""))
            return
        if outer is None and self._whole_minus:
            rules.append((d, v, ("x", com), kind, ""))
        elif outer is not None:
            for n, rl in enumerate(rules):
                if rl[0] == d and rl[1] == v and rl[2] is outer:
                    rules[n] = (d, v, subtract(outer, com), rl[3], rl[4])
        rules.append((d, v, com, COMMON, ""))

    _whole_minus = False   # 新竹縣：「湖南村【7至10鄰為…共同學區】」＝整村基本、其中 7～10 鄰共同；新竹市「大同(建華、三民共同學區)」只列出來的


def subtract(a, b):
    s = {n for x, y in a for n in range(x, y + 1)} - {n for x, y in b for n in range(x, y + 1)}
    return pack(s)


def pack(nums):
    out = []
    for n in sorted(nums):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


# ---------- 各縣市的檔案 → [(學校, 級別, 學校所在區, 預設區, 基本學區文字, 共同學區文字, 備註)] ----------
def _read_pages(job):
    """（給子行程）讀 PDF 的幾頁 → [(頁碼, 文字, [(標題文字, top)], [(表格 top, 列)])]"""
    import pdfplumber   # 只有做學區時才需要；日更用不到
    path, nums = job
    out = []
    with pdfplumber.open(path) as doc:
        for i in nums:
            pg = doc.pages[i]
            lines = [(re.sub(r"\s", "", w["text"]), w["top"]) for w in pg.extract_text_lines()]
            out.append((i, "\n".join(x for x, _ in lines), [x for x in lines if re.search(r"學區(?:劃分)?一覽表", x[0])],
                        [(t.bbox[1], t.extract()) for t in pg.find_tables()]))
    return out


def pages(path, workers=4):
    """PDF 每頁的文字與表格；結果存在同資料夾 <檔名>.tables.json（PDF 沒換就直接用）。"""
    path = Path(path)
    cache = path.with_name(path.name + ".tables.json")
    if cache.exists() and cache.stat().st_mtime >= path.stat().st_mtime:
        return json.loads(cache.read_text(encoding="utf-8"))
    import pdfplumber
    with pdfplumber.open(str(path)) as doc:
        n = len(doc.pages)
    step = 6
    jobs = [(str(path), list(range(i, min(n, i + step)))) for i in range(0, n, step)]
    if len(jobs) == 1 or workers <= 1:
        got = [x for j in jobs for x in _read_pages(j)]
    else:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(min(workers, len(jobs))) as ex:
            got = [x for part in ex.map(_read_pages, jobs) for x in part]
    got.sort(key=lambda x: x[0])
    cache.write_text(json.dumps(got, ensure_ascii=False), encoding="utf-8")
    return json.loads(cache.read_text(encoding="utf-8"))


def name_of(s):
    s = re.sub(r"\s+", "", str(s or "").translate(_FWD))
    return s.replace("台", "臺") if s.startswith("台") else s


def level_of(name, default=None):
    if re.search(r"國小部|國小|小學|實小", name) and "國中部" not in name:
        return "p"
    if re.search(r"國中部|國中|高中|中學", name) and not re.search(r"國中小$|國\(中\)小$", name):
        return "j"
    return default


def glue(rows, ncol_school, ncols_text):
    """PDF 表格列 → 合併同一所學校被拆開的列。學校欄空白＝接上一所；但「空白列＋下一列有校名卻沒文字」＝先出現的文字屬於下一所。"""
    out, pre = [], None
    for n, r in enumerate(rows):
        name = name_of(r[ncol_school])
        texts = [r[c] or "" for c in ncols_text]
        if name:
            row = [name] + texts + [r]
            if pre and not texts[0].strip():
                row[1:1 + len(texts)] = [(a + "\n" + b).strip("\n") for a, b in zip(pre, texts)]
                pre = None
            elif pre and out:
                out[-1][1:1 + len(texts)] = [a + "\n" + b for a, b in zip(out[-1][1:], pre)]
                pre = None
            out.append(row)
        elif any(x.strip() for x in texts):
            nxt = rows[n + 1] if n + 1 < len(rows) else None
            if nxt is not None and name_of(nxt[ncol_school]) and not str(nxt[ncols_text[0]] or "").strip():
                pre = texts
            elif out:
                out[-1][1:1 + len(texts)] = [a + "\n" + b for a, b in zip(out[-1][1:], texts)]
    return out


def glue_split(rows):
    """桃園 PDF：一格文字被切成好幾列，校名在中間那列。欄 1、2 都不是 None 且不是接續時＝新的一格。"""
    out, cur = [], None
    for n, r in enumerate(rows):
        name, text = name_of(r[1]), (r[2] or "")
        if name.startswith("(") and cur and cur[0]:      # 「文青國中小」＋「（國小部）」拆成兩列
            cur[0] += name
            name = ""
            r = [None, None, r[2]]
        body = re.sub(r"\s", "", cur[1]) if cur else ""
        openp = body.count("（") + body.count("(") > body.count("）") + body.count(")") or body.endswith(("，", "、", "-", "－", "【"))
        new = cur is None or (name and cur[0]) or (not name and r[1] is not None and r[2] is not None and cur[0] and not openp)
        if new:
            cur = ["", "", r]
            out.append(cur)
        if name:
            cur[0], cur[2] = name, r
        if not name and not cur[0] and not cur[1].strip() and re.match(r"\s*[（(\d]", text) and len(out) > 1:   # 跨頁：接上一所
            out.pop()
            cur = out[-1]
        flat = re.sub(r"\s", "", text)
        if len(flat) >= 8 and flat in re.sub(r"\s", "", cur[1]):      # 同一格被切出來的重複片段
            continue
        if cur[1].strip() and name and text.strip() and not openp and not new:   # 前面那格已完整、這列自己又有文字 → 前面那格是上一所的
            if len(out) > 1:
                out[-2][1] += "，" + cur[1]
                cur[1] = ""
        cur[1] += "\n" + text
    fin = []
    for c in out:
        if c[0]:
            fin.append(c)
        elif c[1].strip() and fin:      # 沒有校名的尾巴（跨頁）：接上一所
            fin[-1][1] += c[1]
    return fin


def read_taoyuan(src):
    for p in sorted((Path(src) / "tyc").glob("*.pdf")):
        dist = p.stem
        lv = "p"
        rows = {"p": [], "j": []}
        for _i, _txt, titles, tables in pages(p):
            marks = [(top, "j" if "國民中學" in x else "p") for x, top in titles]
            for top, tb in tables:
                before = [m for m in marks if m[0] < top + 5]
                if before:
                    lv = max(before)[1]
                for r in tb:
                    if len(r) >= 3 and name_of(r[1]) != "學校名稱":
                        rows[lv].append(r[:4])
        for k, rs in rows.items():
            last = dist
            for g in glue_split(rs):
                last = name_of(g[2][0]) or last
                yield g[0], k, last, dist, g[1], "", ""


def read_newtaipei(src):
    for fn, lv in (("ntpc_primary.pdf", "p"), ("ntpc_junior.pdf", "j")):
        dist, rows, fixes, fixing = None, {}, {}, False
        for _i, txt, _titles, tables in pages(Path(src) / fn):
            heads = [(top, m.group(1)[-3:]) for x, top in _titles for m in [re.search(r"([\u4e00-\u9fff]{2,3}區)115學年度國[中小]學區", x)] if m]
            if re.search(r"附件", txt[:80]):
                fixing = True
            for top, tb in tables:
                before = [h for h in heads if h[0] < top + 5]
                if before:
                    dist = max(before)[1]
                if not tb or len(tb[0]) < 4 or "序號" in str(tb[0][0]) or any(name_of(x) == "校名" for x in tb[0]):
                    continue
                keep = [r for r in tb if name_of(r[0]) != "學校名稱" and any((x or "").strip() for x in r[:3])]
                (fixes if fixing else rows).setdefault(dist, []).extend(keep)
        done = {}
        for d, rs in rows.items():
            for g in glue(rs, 0, [1, 2]):
                g[0] = re.sub(r"^%s(?=.{2})" % d, "", g[0])
                done[(d, g[0])] = [g[0], lv, d, d, g[1], g[2], ""]
        for d, rs in fixes.items():   # 附件：115.07.01 里鄰調整後的版本，蓋過同校的舊列
            for g in glue(rs, 0, [1, 2]):
                m = re.match(r"([\u4e00-\u9fff]{2}區)(.{2,})", g[0])
                nm = m.group(2) if m else g[0]
                key = next((k for k in done if k[1] == nm and (not m or k[0] == m.group(1))), (m.group(1) if m else d, nm))
                done[key] = [nm, lv, key[0], key[0], g[1], g[2], "115.07.01 里鄰調整後"]
        yield from (tuple(x) for x in done.values())


def _dicts(path):
    return list(csv.DictReader(decode(Path(path).read_bytes()).splitlines()))


def read_hsinchu_city(src):
    dist = {"10018010": "東區", "10018020": "北區", "10018030": "香山區"}
    for fn, lv in (("hcc_primary.csv", "p"), ("hcc_junior.csv", "j")):
        for r in _dicts(Path(src) / fn):
            d = dist.get(r.get("行政區") or r.get("行政區別"), "")
            a, b = r["學區轄里-全部里鄰"].strip(), r["學區轄里-部分里鄰"].strip()
            yield name_of(r["校名"]), lv, d, None, "" if a == "無" else a, ("" if b == "無" else b), "mixed"


def read_hsinchu_county(src):
    """115 學年度 PDF 國中、國小都在同一份。"""
    rows, dist = [], ""
    for _i, _txt, _titles, tables in pages(Path(src) / "hcc_junior.pdf"):
        for _top, tb in tables:
            for r in tb:
                if len(r) >= 3 and name_of(r[1]) != "學校名稱":
                    dist = name_of(r[0]) or dist
                    rows.append([dist] + list(r[1:3]))
    for g in glue(rows, 1, [2]):
        yield g[0], level_of(g[0], "p" if re.search(r"分校|分班", g[0]) else "j"), g[2][0], g[2][0], g[1], "", ""


def read_tainan(src):
    for fn, lv in (("tnn_primary.pdf", "p"), ("tnn_junior.pdf", "j")):
        rows, dist = [], ""
        for _i, _txt, _titles, tables in pages(Path(src) / fn):
            for _top, tb in tables:
                for r in tb:
                    if len(r) >= 5 and "編號" not in name_of(r[0]) and "學校" not in name_of(r[2])[:2]:
                        dist = name_of(r[1]) or dist
                        rows.append([r[0], dist] + list(r[2:5]))
        for g in glue(rows, 2, [3, 4]):
            d = g[3][1]
            yield g[0], lv, d if d.endswith("區") else d + "區", None, g[1], g[2], ""


READERS = {"taoyuan": read_taoyuan, "newtaipei": read_newtaipei, "hsinchu_city": read_hsinchu_city, "hsinchu_county": read_hsinchu_county, "tainan": read_tainan}
_BIG = re.compile(r"★.*$", re.S)
_REF = re.compile(r"([^；、，。()（）]{2,12}?(?:國中|國小|國中部|高中國中部|中小))((?:及[^；、，。()]{2,12}?(?:國中|國小|國中部))*)基本學區(?:各里|之里|里)")


def build_city(city, src, villages):
    """→ {"schools": [[名稱, 級別, 區, 註]], "v": {區: {里: [[範圍, 學校, 類型, 註]…]}}, "unread": [(學校, 字)]}（跨縣市的規則另放 cross）"""
    if city == "taipei":
        return _taipei(src, villages)
    sc = Scanner(villages)
    sc._sticky = city == "tainan"
    sc._whole_minus = city == "hsinchu_county"
    schools, rules, unread, refs, seen = [], [], [], [], {}
    for name, lv, sd, dist, base, common, note in READERS[city](src):
        big = _BIG.search(base) or _BIG.search(common)
        base, common = _BIG.sub("", base), _BIG.sub("", common)
        exp = re.search(r"實驗教育學校[，,]?可招收設籍本市學生。?", clean(base + common))
        base, common = (re.sub(r"實\s*驗\s*教\s*育\s*學\s*校[\s\S]*?學\s*生\s*。?", "", x) for x in (base, common))
        info = re.sub(r"\s+", "", big.group(0))[:120] if big else exp.group(0) if exp else ("" if note == "mixed" else note)
        key = (name, lv, sd)
        if key not in seen:
            seen[key] = len(schools)
            schools.append([name, lv, sd, info])
        n = seen[key]
        for text, kind in ((base, BASIC), (common, BASIC if note == "mixed" else COMMON)):
            c = clean(text)
            for m in _REF.finditer(c):
                refs.append((n, sd, lv, [x for x in re.split("及", m.group(1) + m.group(2)) if x]))
            c = _REF.sub("", c)
            if city == "hsinchu_city" and dist is None:   # 里名全市不重複：不靠區
                rs, un = _citywide(sc, c, sd, kind)
            else:
                rs, un = [], []
                for part, dd in (_by_item(sc, c, dist) if city == "newtaipei" else [(c, dist)]):
                    a, b = sc.scan(part, dd, kind)
                    rs, un = rs + a, un + b
            rules += [(d, v, r, n, k, nt) for d, v, r, k, nt in rs]
            unread += [(name, x) for x in un]
    names = {}
    for i, s in enumerate(schools):
        names.setdefault((s[1], re.sub(r"[()]", "", s[0])), []).append(i)
    base_of = {}
    for d, v, r, n, k, nt in rules:
        if k == BASIC:
            base_of.setdefault(n, []).append((d, v, r, nt))
    for n, sd, lv, who in refs:
        for w in who:
            w2 = re.sub(r"^.{1,2}區(?=.{2})", "", w)
            hit = names.get((lv, w2)) or names.get((lv, w))
            if not hit:
                unread.append((schools[n][0], w + "基本學區各里"))
                continue
            hit = min(hit, key=lambda i: schools[i][2] != sd)
            rules += [(d, v, r, n, COMMON, nt) for d, v, r, nt in base_of.get(hit, [])]
    return finish(schools, rules, villages, unread)


def _by_item(sc, text, dist):
    """新北：一項裡的里不在本區、也沒寫區名時（例：永和國小「一、安平里、中安里…」其實是中和區）→ 找唯一一個全部都有的區。"""
    text = text.replace("三峽文化部落", "三峽區")
    text = re.sub(r"因地理環境特殊[^；]*", "", text)
    for part in text.split("；"):
        dd = dist
        bare = vkey(re.sub(r"【[^】]*】|\([^()]*\)", "", part))
        if part and not re.search(r"[\u4e00-\u9fff]{2}區", bare):
            names = [x for x in re.split(r"[、，。\s]|等?里", bare) if len(x) in (2, 3)]
            if names and any(x not in sc.v.get(dist, {}) for x in names):
                ok = [d for d in sc.dists if all(x in sc.v[d] for x in names)]
                dd = ok[0] if len(ok) == 1 else dist
        yield part, dd


def _citywide(sc, text, sd, kind):
    """新竹市：里名全市唯一，逐區試，先試學校所在區。"""
    one = Scanner({"全市": {v: 1 for vs in sc.v.values() for v in vs.values()}})
    where = {v: d for d, vs in sc.v.items() for v in vs.values()}
    rs, un = one.scan(text, "全市", kind)
    return [(where[v], v, r, k, nt) for _, v, r, k, nt in rs], un


def _taipei(src, villages):
    schools, idx, rules, cross = [], {}, [], []
    for fn, lv in (("tpe_primary.csv", "p"), ("tpe_junior.csv", "j")):
        for r in _dicts(Path(src) / fn):
            nm = re.sub(r"^市立", "", name_of(r["學校名稱"]))
            if (nm, lv) not in idx:
                idx[(nm, lv)] = len(schools)
                schools.append([nm, lv, "", ""])
            d, v = r["鄉鎮市區"], r["村里"].replace("?", "廍") if "糖" in r["村里"] else r["村里"]
            a, b = int(r["（起始）鄰"] or 1), int(r["（結束）鄰"] or 999)
            k = COMMON if (r.get("共同學區學校") or "").strip() else BASIC
            row = (d, v, 0 if a <= 1 and b >= 99 else [[a, b]], idx[(nm, lv)], k, "")
            (rules if d in villages else cross).append(row)
    out = finish(schools, rules, villages, [])
    out["cross"] = [("新北市" + d, v, r, schools[n], k, "") for d, v, r, n, k, _ in cross]
    return out


def finish(schools, rules, villages, unread):
    """展開整區與「除外」，同校同里同類型合併，輸出成 {區: {里: [...]}}。"""
    merged, cross = {}, []
    com = {}
    for d, v, r, n, k, nt in rules:
        if k == COMMON and not nt:
            com.setdefault((d, v, n), []).append(r)
    more = []
    for d, v, r, n, k, nt in rules:
        if d not in villages:
            cross.append((d, v, r if not isinstance(r, tuple) else ["x"] + r[1], schools[n], k, nt))
        elif v == "*" and k == BASIC:
            for vv in villages[d]:
                c = com.get((d, vv, n))
                if not c:
                    more.append((d, vv, 0, n, k, nt))
                elif not any(x == 0 or isinstance(x, tuple) for x in c):
                    more.append((d, vv, ("x", [y for x in c for y in x]), n, k, nt))
        else:
            more.append((d, v, r, n, k, nt))
    rules = more
    for d, v, r, n, k, nt in rules:
        for vv in (villages.get(d, {}) if v == "*" else [v]):
            merged.setdefault((d, vv, n, k, nt), []).append(r)
    out = {}
    for (d, v, n, k, nt), rs in merged.items():
        if any(r == 0 for r in rs):
            r = 0
        elif any(isinstance(x, tuple) for x in rs):
            ex = [x[1] for x in rs if isinstance(x, tuple)]
            r = ["x"] + pack({i for a, b in ex[0] for i in range(a, b + 1)})
        else:
            r = pack({i for x in rs for a, b in x for i in range(a, b + 1)})
        out.setdefault(d, {}).setdefault(v, []).append([r, n, k, nt])
    for vs in out.values():
        for v, rs in vs.items():
            rs.sort(key=lambda x: (schools[x[1]][1] != "p", x[2], schools[x[1]][0]))
    return {"schools": schools, "v": out, "unread": unread, "cross": cross}


def match(rng, nb):
    if rng == 0:
        return True
    if rng and rng[0] == "x":
        return not any(a <= nb <= b for a, b in rng[1:])
    return any(a <= nb <= b for a, b in rng)


def lookup(doc, d, v, nb):
    """→ [[學校名稱, 級別, 類型, 註]…]（測試與統計用；地圖上用同樣的判斷）"""
    return [[doc["schools"][n][0], doc["schools"][n][1], k, nt] for r, n, k, nt in doc["v"].get(d, {}).get(v, []) if match(r, nb)]
