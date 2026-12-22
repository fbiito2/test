"""新聞與輿論的整理（純計算，不呼叫 AI）：
- 比對標題裡提到哪些股票（中央社標題、PTT 標題共用）；
- 挑出要交給 AI 的中央社標題（提到篩選名單股票的、和設定的關鍵詞有關的）；
- 整理每檔股票最近 7 天的重大訊息（排除例行公告）；
- 整理 PTT 股票板最近 7 天的篇數與各股票被提到的篇數（只有計數，沒有標題）。

AI 依這些事實判斷「新聞輿論對個股的影響」（stock_news），程式把它換成篩選分數的「新聞輿論」一項。"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from twanalyst import stocknews
from twanalyst.stocknews import base_name
from twanalyst.store import Connection

# 代號要像獨立的一個詞：前後不能是英數字；後面接這些字時多半是數量或年份（2026年、2025元、1800點），不算
_CODE = re.compile(r"(?<![0-9A-Za-z$])(\d{4,6}[A-Z]?)(?![0-9A-Za-z年元點%％萬億張股次月日號個名人家件筆檔天週])")
# 看起來像年份的代號（2027 大成鋼、2030 彰源…）只用名稱比對：標題裡的「2027學年」多半是年份（2026-12-11 實際遇到）
YEARLIKE = range(1990, 2051)

DEFAULT_ROUTINE = [
    "法說會", "法人說明會", "法人說會", "投資論壇", "投資人會議", "投資人說明會", "產業論壇", "Conference",
    "自結", "營收", "營運績效", "營運成績", "業績資料", "財務及業務資料",
    "資金貸與", "背書保證", "衍生性", "理財商品", "同一有價證券", "更正", "補充公告", "名稱由", "簡稱由", "面額由",
    "基準日", "配息率", "穩定價格操作", "詐騙", "代表人異動", "資安長", "稽核主管", "發言人",
    "注意交易資訊", "股價異常",   # 成交異常時依規定發的制式公告，沒有說明公司發生什麼事
]


_HAN = re.compile(r"[一-鿿]")
# 兩個字的簡稱前面或後面是這些字時，多半真的在講那家公司（「面板廠友達光電」「和椿看好」「威剛等 4 公司」）
_BEFORE_NAME = re.compile(r"(?:[廠商與]|攜手|聯手|調[升降]|[升降]評|點名|[買賣]超|取得)$")
_AFTER_NAME = re.compile(
    r"[股與和及跟等攜擬將獲拿搶看估砸喊宣也董總執法營明今旗遭被逾漲跌在赴]|科技|電子|電機|光電|精密|機械|工業|企業|控股|集團|副總|首次|"
    r"子公司|合作|打造|目標價|受惠|普通股|擴產|擴廠|產能")
_AND = frozenset(["", "和", "及", "跟", "與"])   # 兩家公司的名稱連著寫，中間最多隔這個字


class StockMatcher:
    """names：代號 → 名稱與別名。aliases：太常見、會和一般用語混淆的簡稱 → 改用來比對的全名（空清單＝不用名稱比對）。
    名稱比對時長的優先（「長榮航」不會同時算成「長榮」）；代號只比對篩選名單裡的。

    兩個字的簡稱很容易剛好出現在別的詞裡。2026-12-22 查近 11 天的中央社標題：120 次比對有 12 次配錯，例如「新產線」→ 新產、
    「韓亞航空」→ 亞航、「重大成果」→ 大成、「美國建國」→ 國建、「角力新局」→ 力新。所以兩個字的簡稱要像獨立的一個詞才算：
    前面或後面是標題的頭尾、標點、空白、數字、英文，或和另一家公司的名稱連著（「廣達和緯創」），或前後接著 _BEFORE_NAME、
    _AFTER_NAME 的字。全是英文字母與數字的名稱，前後不能再接英文字母或數字。
    這樣擋不掉的（「…AI 新產線…」前面剛好是空白、「謝裕民」是人名）寫在 traps：含有簡稱、但不是在講那家公司的詞。
    others：不在篩選名單裡的公司名稱；其中含有名單內簡稱的（長榮航太含有長榮航）也當成 traps。"""

    def __init__(self, names: dict[str, Iterable[str]], aliases: dict[str, list[str]] | None = None,
                 traps: Iterable[str] = (), others: Iterable[str] = ()):
        aliases = aliases or {}
        self.codes = set(names)
        self.term_code: dict[str, str | None] = {}
        self.spellings: dict[str, set[str]] = {}   # 每檔的所有寫法，包括太常見而不拿來比對的簡稱（about 用）
        for code, ns in names.items():
            own = self.spellings.setdefault(code, set())
            for n in ns:
                n = str(n or "").strip()
                if len(n) < 2:
                    continue
                own |= {n, stocknews.bare_name(n)}
                for term in (aliases[n] if n in aliases else [n]):
                    term = str(term).strip()
                    if len(term) >= 2:
                        self.term_code.setdefault(term, code)
                        own.add(term)
        known = {t for own in self.spellings.values() for t in own}
        longer = [t for t in {str(o or "").strip() for o in others} if len(t) > 2 and any(k in t and k != t for k in known)]
        for t in [*traps, *longer]:   # 比簡稱長，會先被比對到，然後不算任何一家
            t = str(t).strip()
            if t and t not in self.term_code:
                self.term_code[t] = None
        terms = sorted(self.term_code, key=len, reverse=True)
        self._names = re.compile("|".join(re.escape(t) for t in terms)) if terms else None

    def _hits(self, text: str) -> Iterable[tuple[str, str, int, int, bool]]:
        """（簡稱, 代號, 起, 訖, 算不算）；不算的留著給檢查用。"""
        ms = [(m.start(), m.end(), m.group(0)) for m in self._names.finditer(text)] if self._names is not None else []
        for i, (a, b, term) in enumerate(ms):
            code = self.term_code[term]
            if code is None:
                continue
            beside = (i > 0 and text[ms[i - 1][1]:a] in _AND and self.term_code[ms[i - 1][2]]) or (
                i + 1 < len(ms) and text[b:ms[i + 1][0]] in _AND and self.term_code[ms[i + 1][2]])
            yield term, code, a, b, bool(_stands(text, a, b) or (beside and not term.isascii()))

    def find(self, text: str) -> list[str]:
        text = text or ""
        found: list[str] = []
        for _, c, _, _, ok in self._hits(text):
            if ok and c not in found:
                found.append(c)
        for m in _CODE.finditer(text):
            c = m.group(1)
            if c in self.codes and c not in found and not (c.isdigit() and int(c) in YEARLIKE):
                found.append(c)
        return found

    def about(self, code: str, title: str) -> bool:
        """資料來源說這則是這檔的新聞，標題真的在講它嗎？FinMind 的歸類大致是看標題有沒有寫到公司（2026-12-22 查 2,698 則，
        只有 2 則沒寫到簡稱或代號），所以會配錯：有一則社會新聞裡的綽號剛好含有某家公司的簡稱，就歸給了那家公司。

        find 認得就算。find 不認的（「上銀」「創意」這類一般用語的簡稱，或夾在句子中間的兩個字），既然來源已經歸給這檔，條件放寬成：
        拿掉別家公司較長的名稱與 name_traps 之後，簡稱還像獨立的一個詞；不像的話，標題要有講到原因（stocknews.REASON）。"""
        title = title or ""
        if code in self.find(title):
            return True
        told = bool(stocknews.REASON.search(title))
        own = self.spellings.get(code, set())
        rest = title
        for t in sorted((t for t in self._not_mine(code) if any(n in t and n != t for n in own)), key=len, reverse=True):
            rest = rest.replace(t, "□")
        for n in own:
            at = rest.find(n)
            while at >= 0:
                if _stands(rest, at, at + len(n)) or (told and not n.isascii()):
                    return True
                at = rest.find(n, at + 1)
        return False

    def without_names(self, text: str) -> str:
        """拿掉標題裡的公司名稱（不含 traps）：看標題講了什麼事時，名稱本身的字不能算（「某某資安」不等於資安事件）。"""
        return self._names.sub(lambda m: "" if self.term_code[m.group(0)] else m.group(0), text) if self._names else text

    def _not_mine(self, code: str) -> set[str]:
        """不屬於這檔的所有名稱：別家公司的，和不算任何一家的。"""
        return {t for t, c in self.term_code.items() if c != code} | {
            t for c, own in self.spellings.items() if c != code for t in own}


def _stands(text: str, a: int, b: int) -> bool:
    """text[a:b] 這個名稱在標題裡像不像獨立的一個詞（規則見 StockMatcher）。三個字以上的中文名稱不必看前後。"""
    left, right = text[max(0, a - 1):a], text[b:b + 1]
    if text[a:b].isascii():
        return not re.match(r"[0-9A-Za-z]", left) and not re.match(r"[0-9A-Za-z]", right)
    return bool(b - a > 2 or not _HAN.match(left) or not _HAN.match(right)
                or _BEFORE_NAME.search(text[max(0, a - 2):a]) or _AFTER_NAME.match(text, b))


def matcher_for(conn: Connection, cfg) -> tuple[StockMatcher, dict[str, str]]:
    """篩選名單成員與追蹤標的（觀察清單、持股）的比對器，以及 代號 → 名稱。"""
    from twanalyst import universe

    names: dict[str, list[str]] = {}
    label: dict[str, str] = {}

    def both(name: str) -> list[str]:
        """簡稱帶註記的（「國巨*」「世芯-KY」），媒體標題通常只寫前面：兩種都比對。2026-12-22 之前只比對帶註記的，
        所以標題寫「國巨」的新聞從來沒有算到國巨。"""
        return list(dict.fromkeys([name, base_name(name)]))

    for m in universe.member_rows(conn):
        if m.get("name"):
            names.setdefault(m["code"], []).extend(both(m["name"]))
            label[m["code"]] = m["name"]
    for t in cfg.targets:
        names.setdefault(t.code, []).extend([*both(t.name), *t.aliases])
        label.setdefault(t.code, t.name)
    held = {h.code for h in cfg.holdings}
    for r in conn.execute("SELECT code, name FROM securities").fetchall():  # 持股的名稱存在這裡
        if r["code"] in held and r["name"] and r["code"] not in names:
            names[r["code"]] = both(r["name"])
            label[r["code"]] = r["name"]
    others = [base_name(r["name"]) for r in conn.execute("SELECT code, name FROM universe WHERE member=0").fetchall()
              if r["name"] and r["code"] not in names]
    aliases = {str(k): [str(x) for x in (v or [])] for k, v in (cfg.s("news", "ambiguous_names", default={}) or {}).items()}
    return StockMatcher(names, aliases, cfg.s("news", "name_traps", default=[]) or [], others), label


def is_routine(subject: str, patterns: Iterable[str]) -> bool:
    return any(p and p in subject for p in patterns)


# 重大訊息的「說明」欄是一串編號欄位（1.事實發生日:… 2.公司名稱:… 5.傳播媒體名稱:… 6.報導內容:…）。
# 摘錄給 AI 時略過只是表頭的欄位，以及內容是「無」「不適用」的欄位；其餘照原順序接起來。
_BODY_FIELD = re.compile(r"(?:(?<=\s)|^)\d{1,2}[.、](?=[^\d\s])")
_BODY_HEADER = ("事實發生日", "公司名稱", "與公司關係", "相互持股比例", "事實發生主體")
_BODY_EMPTY = {"", "無", "不適用", "否", "是", "na", "n/a"}


def announcement_note(body: str | None, n: int) -> str:
    """公告「說明」欄的摘錄，最多 n 個字（n <= 0 就不摘）。2026-12-13 加入：AI 在 12-12 的週報列出
    「公司澄清媒體報導，但沒有被澄清的報導內容」「受裁罰，但沒有原因」兩條資料缺口，這些內容其實就在說明欄裡。"""
    text = " ".join(str(body or "").split())
    if n <= 0 or not text:
        return ""
    parts = []
    for field in _BODY_FIELD.split(text):
        field = field.strip(" ；;")
        if not field:
            continue
        m = re.match(r"([^:：]{1,30})[:：]\s*(.*)$", field, re.S)
        label, content = (m.group(1).strip(), m.group(2).strip()) if m else ("", field)
        if any(label.startswith(h) for h in _BODY_HEADER) or content.strip(" 。.").lower() in _BODY_EMPTY:
            continue
        parts.append(f"{label}：{content}" if label else content)
    return _short("；".join(parts), n)


def _since(as_of: date, days: int) -> date:
    return as_of - timedelta(days=days - 1)


def _utc_stamp(d: date) -> str:
    """台北時間 d 的 00:00 換成 GDELT／articles 表的 UTC 時間字串。"""
    start = datetime(d.year, d.month, d.day, tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)
    return start.strftime("%Y%m%dT%H%M%SZ")


def taipei_time(seendate: str | None) -> str:
    """20261211T011610Z → 2026-12-11 09:16（台北時間）。"""
    if not seendate:
        return "—"
    try:
        ts = datetime.strptime(seendate, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return "—"
    return ts.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")


def cna_week(conn: Connection, cfg, as_of: date, matcher: StockMatcher) -> dict:
    """最近 days 天的中央社標題：全部的篇數、各分類篇數、提到各股票的篇數，以及要交給 AI 的標題。"""
    ncfg = cfg.s("news", default={}) or {}
    days = int(ncfg.get("days", 7))
    terms = [str(t) for t in ncfg.get("cna_terms") or []]
    per_stock_max = int(ncfg.get("cna_per_stock", 3))
    max_stock = int(ncfg.get("cna_max_stock_headlines", 60))
    max_theme = int(ncfg.get("cna_max_theme_headlines", 50))
    lo = _utc_stamp(_since(as_of, days))
    hi = _utc_stamp(as_of + timedelta(days=1))
    rows = [dict(r) for r in conn.execute(
        "SELECT url, title, seendate, category FROM articles WHERE theme='cna' AND seendate>=? AND seendate<? "
        "ORDER BY seendate DESC", (lo, hi)).fetchall()]
    by_cat = Counter(r["category"] or "—" for r in rows)
    mentions: Counter = Counter()
    for r in rows:
        r["codes"] = matcher.find(r["title"] or "")
        r["terms"] = [t for t in terms if t in (r["title"] or "")]
        mentions.update(r["codes"])
    # 提到股票的標題：每檔最多 per_stock_max 則（最新的），總共最多 max_stock 則
    picked: list[dict] = []
    used: Counter = Counter()
    seen: set[str] = set()
    for r in rows:
        if len(picked) >= max_stock:
            break
        codes = [c for c in r["codes"] if used[c] < per_stock_max]
        if not codes:
            continue
        for c in codes:
            used[c] += 1
        picked.append({**r, "kind": "stock"})
        seen.add(r["url"])
    # 和關鍵詞有關、但沒提到股票的標題：符合的關鍵詞多的優先，一樣多的新的優先（rows 已經是新的在前，sorted 是穩定排序）
    themed = sorted((r for r in rows if r["url"] not in seen and r["terms"]), key=lambda r: -len(r["terms"]))
    themed = sorted(themed[:max_theme], key=lambda r: r["seendate"] or "", reverse=True)
    picked += [{**r, "kind": "theme"} for r in themed]
    first = min((r["seendate"] for r in rows if r["seendate"]), default=None)
    last = max((r["seendate"] for r in rows if r["seendate"]), default=None)
    return {"days": days, "n": len(rows), "by_category": dict(by_cat), "mentions": dict(mentions),
            "first": taipei_time(first), "last": taipei_time(last), "headlines": picked}


def announcements_week(conn: Connection, cfg, as_of: date, codes: set[str]) -> dict:
    """最近 days 天的重大訊息（只算篩選名單與追蹤標的）：每檔的非例行公告與總則數。"""
    ncfg = cfg.s("news", default={}) or {}
    days = int(ncfg.get("days", 7))
    routine = [str(p) for p in (ncfg.get("routine_subjects") or DEFAULT_ROUTINE)]
    max_stocks = int(ncfg.get("announce_max_stocks", 50))
    per_stock = int(ncfg.get("announce_per_stock", 4))
    body_chars = int(ncfg.get("announce_body_chars", 200))
    lo = _since(as_of, days).isoformat()
    rows = [dict(r) for r in conn.execute(
        "SELECT code, name, ann_date, ann_time, subject, body FROM announcements WHERE ann_date>=? AND ann_date<=? "
        "ORDER BY ann_date DESC, ann_time DESC", (lo, as_of.isoformat())).fetchall()]
    total = len(rows)
    dates = sorted({r["ann_date"] for r in rows})
    kept: dict[str, list[dict]] = defaultdict(list)
    n_routine = 0
    for r in rows:
        if r["code"] not in codes:
            continue
        if is_routine(r["subject"], routine):
            n_routine += 1
            continue
        kept[r["code"]].append(r)
    order = sorted(kept, key=lambda c: (-len(kept[c]), c))[:max_stocks]
    first_ever = conn.execute("SELECT MIN(ann_date) AS d FROM announcements").fetchone()["d"]
    stocks = []
    for c in order:
        # 同一天同一個主旨的多則公告（例如分批取得機器設備）合併成一項，count 是則數
        items: list[dict] = []
        for r in kept[c]:
            same = next((i for i in items if (i["ann_date"], i["subject"]) == (r["ann_date"], r["subject"])), None)
            if same:
                same["count"] += 1
            else:
                # 只留摘錄（note），不把整段說明放進事實包（事實包會整份存進資料庫）
                item = {k: v for k, v in r.items() if k != "body"}
                items.append({**item, "count": 1, "note": announcement_note(r.get("body"), body_chars)})
        stocks.append({"code": c, "name": kept[c][0]["name"], "n": len(kept[c]), "items": items[:per_stock]})
    return {"days": days, "dates": dates, "n_all": total, "n_routine": n_routine, "first_ever": first_ever,
            "stocks": stocks}


def ptt_week(conn: Connection, cfg, as_of: date, label: dict[str, str]) -> dict | None:
    """PTT 股票板報告日之前 days 天（不含報告日當天：那天還沒過完）：每日篇數、各股票被標題提到的篇數與
    「[標的]」文的多空篇數（只有計數）。"""
    ncfg = cfg.s("news", default={}) or {}
    days = int(ncfg.get("days", 7))
    top = int(ncfg.get("ptt_top", 15))
    lo, hi = (as_of - timedelta(days=days)).isoformat(), (as_of - timedelta(days=1)).isoformat()
    posts = conn.execute("SELECT date, value FROM series_obs WHERE source='ptt' AND series_id='posts' "
                         "AND date>=? AND date<=? ORDER BY date", (lo, hi)).fetchall()
    if not posts:
        return None
    base_lo = (date.fromisoformat(lo) - timedelta(days=28)).isoformat()
    base = conn.execute("SELECT COUNT(*) AS n, SUM(value) AS s FROM series_obs WHERE source='ptt' AND series_id='posts' "
                        "AND date>=? AND date<?", (base_lo, lo)).fetchone()
    agg: dict[str, Counter] = {"mention": Counter(), "bull": Counter(), "bear": Counter()}
    for r in conn.execute("SELECT series_id, SUM(value) AS v FROM series_obs WHERE source='ptt' AND date>=? AND date<=? "
                          "AND (series_id LIKE 'mention:%' OR series_id LIKE 'bull:%' OR series_id LIKE 'bear:%') "
                          "GROUP BY series_id", (lo, hi)).fetchall():
        kind, code = str(r["series_id"]).split(":", 1)
        if r["v"]:
            agg[kind][code] += int(r["v"])
    prev: Counter = Counter()
    for r in conn.execute("SELECT series_id, SUM(value) AS v FROM series_obs WHERE source='ptt' AND date>=? AND date<? "
                          "AND series_id LIKE 'mention:%' GROUP BY series_id", (base_lo, lo)).fetchall():
        if r["v"]:
            prev[str(r["series_id"]).split(":", 1)[1]] += int(r["v"])
    n_days = len(posts)
    base_days = int(base["n"] or 0)
    stocks = []
    for code, n in agg["mention"].most_common():
        if code not in label:
            continue
        stocks.append({"code": code, "name": label[code], "n": n, "bull": agg["bull"].get(code, 0),
                       "bear": agg["bear"].get(code, 0),
                       "prev_per_day": (prev.get(code, 0) / base_days) if base_days else None})
        if len(stocks) >= top:
            break
    total = sum(float(r["value"] or 0) for r in posts)
    return {"days": days, "first": posts[0]["date"], "last": posts[-1]["date"], "n_days": n_days,
            "posts": int(total), "per_day": total / n_days if n_days else None,
            "base_days": base_days, "base_per_day": (float(base["s"] or 0) / base_days) if base_days else None,
            "stocks": stocks}


def _short(s: str, n: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def announcement_text(s: dict, name: str, subject_chars: int) -> str:
    """一檔股票的重大訊息事實（s 是 announcements_week 的 stocks 裡的一筆）。"""
    items = "；".join(f"{r['ann_date'][5:]} {_short(r['subject'], subject_chars)}"
                     + (f"（{r['count']} 則）" if r.get("count", 1) > 1 else "")
                     + (f"〔說明：{r['note']}〕" if r.get("note") else "") for r in s["items"])
    shown = sum(r.get("count", 1) for r in s["items"])
    more = f"（另有 {s['n'] - shown} 則未列）" if s["n"] > shown else ""
    return f"[重大訊息] {s['code']} {name}：{s['n']} 則非例行公告：{items}{more}"


def missing_announcements(conn: Connection, cfg, as_of: date, codes: Iterable[str]) -> dict[str, str]:
    """這幾檔的重大訊息事實（代號 → 文字；沒有非例行公告的不在裡面）。第一次呼叫只列得下公告最多的幾檔
    （news.announce_max_stocks），候選股自己只有一則時會被擠掉——偏偏那一則可能就是「澄清媒體報導」。"""
    codes = set(codes)
    if not codes:
        return {}
    chars = int((cfg.s("news", default={}) or {}).get("announce_subject_chars", 80))
    return {s["code"]: announcement_text(s, s["name"], chars) for s in announcements_week(conn, cfg, as_of, codes)["stocks"]}


# ---------- 個股新聞標題（FinMind 彙整的各家媒體，2026-12-22 加入） ----------

def headline_facts(conn: Connection, cfg, as_of: date, add, sections: dict, order: list[str]) -> list[str]:
    """第一階段的個股新聞事實（C 開頭）：一筆總覽，加上最多 first_max_stocks 檔、每檔幾件標題。
    order：希望先給 AI 看的順序（比較可能進候選的在前），不在裡面的排在後面。
    併進 sections 的 news_by_code、news_stocks（AI 可以對這些股票表態）。回傳警示。"""
    s = lambda key, default: cfg.s("stocknews", key, default=default)  # noqa: E731
    if not s("enabled", True):
        return []
    matcher, label = matcher_for(conn, cfg)
    wk = stocknews.week(conn, cfg, as_of, label, matcher)
    if not wk["n_raw"]:
        return ["個股新聞（stocknews）最近沒有收到任何標題，原因見「資料狀態」表"]
    stocks = wk["stocks"]
    # 只有「有講到原因或事件」的股票才值得佔第一次的名額；其餘等進了候選再看
    told = [c for c in stocks if stocknews.REASON.search(stocks[c][0]["title"])]
    rank = {c: i for i, c in enumerate(order)}
    told.sort(key=lambda c: (rank.get(c, len(rank)), -len(stocks[c]), c))
    chosen = told[:int(s("first_max_stocks", 60))]
    per = int(s("first_per_stock", 3))
    lost = "、".join(f"{k} {v}" for k, v in sorted(wk["dropped"].items(), key=lambda kv: -kv[1]))
    fid = add("C", "stocknews",
              f"[個股新聞] 各家媒體的標題（FinMind 彙整）：最近 {wk['days']} 天（{wk['first']}～{wk['last']}）收到 {wk['n_raw']:,} 則"
              + (f"，不算新聞的濾掉（{lost}）" if lost else "")
              + f"，同一件事合成一件之後，{len(label)} 檔裡 {len(stocks)} 檔有新聞。以下逐檔列出其中 {len(chosen)} 檔，"
              f"每檔最多 {per} 件（標題講到原因或事件的優先）；括號是媒體，「等 N 家」是有幾家報導同一件事。"
              "沒有 C 事實的股票＝沒有列出或沒有收到，不代表沒有事")
    out = []
    by_code = sections.setdefault("news_by_code", {})
    for c in chosen:
        items = stocks[c][:per]
        cid = add("C", "stocknews", stocknews.stock_text(c, label[c], items, len(stocks[c]), wk["days"]), c)
        by_code.setdefault(c, []).append(cid)
        out.append({"code": c, "name": label[c], "id": cid, "n": len(stocks[c]), "items": items})
    sections["news_stocks"] = [{"code": c, "name": label.get(c, c), "fact_ids": ids}
                               for c, ids in sorted(by_code.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    sections["stocknews"] = {"id": fid, "days": wk["days"], "n_raw": wk["n_raw"], "n_stocks": len(stocks), "n_codes": len(label),
                             "stocks": out}
    return []


def headline_facts_for(conn: Connection, cfg, as_of: date, add, sections: dict, names: dict[str, str]) -> dict[str, list[str]]:
    """第二階段：候選、持股、固定追蹤的個股新聞，每檔最多 per_stock 件（第一階段給過的不重複列）。
    回傳 代號 → 這次新增的事實編號；sections["stocknews_targets"] 存每檔的完整清單，給報告列標題與連結。"""
    if not cfg.s("stocknews", "enabled", default=True) or not names:
        return {}
    per = int(cfg.s("stocknews", "per_stock", default=6))
    wk = stocknews.week(conn, cfg, as_of, names, matcher_for(conn, cfg)[0])
    before = {s["code"]: s for s in (sections.get("stocknews") or {}).get("stocks") or []}
    new: dict[str, list[str]] = {}
    shown: dict[str, dict] = {}
    for code, name in names.items():
        items = wk["stocks"].get(code) or []
        if not items:
            continue
        had = before.get(code)
        seen = {it["title"] for it in had["items"]} if had else set()
        top = items[:per]
        rest = [it for it in top if it["title"] not in seen]
        if rest:
            new[code] = [add("C", "stocknews", stocknews.stock_text(code, name, rest, len(items), wk["days"], rest=bool(had)), code)]
        shown[code] = {"n": len(items), "items": top, "ids": ([had["id"]] if had else []) + new.get(code, [])}
    sections["stocknews_targets"] = shown
    return new


def global_facts(conn: Connection, cfg, as_of: date, add) -> dict:
    """第一階段的新聞輿論事實，add(prefix, cat, text, code=None) 會回傳事實編號：
      N：中央社標題的總覽；H：中央社標題（標示「中央社」）；B：重大訊息（每檔一筆＋總覽）；R：PTT 股票板的篇數（只有計數）。
    回傳要放進事實包 sections 的內容；news_stocks 是 AI 可以表態（stock_news）的股票，news_by_code 是每檔相關的事實編號。"""
    from twanalyst.sources.cna import FEED_LABELS

    matcher, label = matcher_for(conn, cfg)
    by_code: dict[str, list[str]] = defaultdict(list)
    out: dict = {}

    cw = cna_week(conn, cfg, as_of, matcher)
    if cw["n"]:
        cats = "、".join(f"{FEED_LABELS.get(k, k)} {v}" for k, v in sorted(cw["by_category"].items(), key=lambda kv: -kv[1]))
        top = sorted(cw["mentions"].items(), key=lambda kv: (-kv[1], kv[0]))[:10]
        text = f"[中央社] 最近 {cw['days']} 天收到的中央社新聞標題 {cw['n']} 則（{cw['first']}～{cw['last']}；{cats}）"
        if top:
            text += "；標題提到最多次的股票：" + "、".join(f"{c} {label.get(c, c)} {n} 則" for c, n in top)
        text += (f"。H 開頭、標示「中央社」的事實是其中 {len(cw['headlines'])} 則：提到篩選名單或追蹤標的的"
                 f"（每檔最多 {int((cfg.s('news', default={}) or {}).get('cna_per_stock', 3))} 則），以及和追蹤題材關鍵詞有關的")
        cw["id"] = add("N", "news", text)
        for h in cw["headlines"]:
            parts = []
            if h["codes"]:
                parts.append("提到：" + "、".join(f"{c} {label.get(c, c)}" for c in h["codes"]))
            if h["terms"]:
                parts.append("關鍵詞：" + "、".join(h["terms"]))
            cat = FEED_LABELS.get(h["category"], h["category"] or "—")
            h["time"] = taipei_time(h["seendate"])
            h["id"] = add("H", "headline", f"[中央社｜{cat}] {h['time']}：{h['title']}"
                                           + (f"（{'；'.join(parts)}）" if parts else ""))
            for c in h["codes"]:
                by_code[c].append(h["id"])
    out["cna"] = cw

    aw = announcements_week(conn, cfg, as_of, set(label))
    if aw["n_all"]:
        ncfg = cfg.s("news", default={}) or {}
        subj_max = int(ncfg.get("announce_subject_chars", 80))
        text = (f"[重大訊息] 上市櫃公司重大訊息：最近 {aw['days']} 天收到發言日 {aw['dates'][0]}～{aw['dates'][-1]} 的 "
                f"{aw['n_all']} 則（證交所與櫃買中心的開放資料只提供最近一個發言日、沒有歷史，"
                f"資料庫裡最早的發言日是 {aw['first_ever']}）；"
                f"篩選名單與追蹤標的有非例行公告的 {len(aw['stocks'])} 檔（例行的法說會、自結損益與營收、資金貸與與背書保證等 "
                f"{aw['n_routine']} 則不列）")
        if any(r.get("note") for s in aw["stocks"] for r in s["items"]):
            text += "。逐檔事實裡〔說明：…〕是公告「說明」欄的原文摘錄（例如被澄清的報導內容與公司的回應、受裁罰的原因）"
        aw["id"] = add("B", "announcement", text)
        for s in aw["stocks"]:
            s["id"] = add("B", "announcement", announcement_text(s, label.get(s["code"], s["name"]), subj_max), s["code"])
            by_code[s["code"]].append(s["id"])
    out["announcements"] = aw

    pw = ptt_week(conn, cfg, as_of, label) if cfg.s("ptt", "enabled", default=False) else None
    if pw:
        base = (f"；之前 {pw['base_days']} 天平均每天 {pw['base_per_day']:.0f} 篇" if pw["base_per_day"]
                else "；還沒有更早的資料可以比較")
        text = (f"[PTT 股票板] {pw['first']}～{pw['last']}（{pw['n_days']} 天）共 {pw['posts']} 篇，"
                f"平均每天 {pw['per_day']:.0f} 篇{base}。程式只計算篇數，不讀內文、也不提供標題；"
                "R 開頭的逐檔事實是標題提到這檔股票的篇數")
        pw["id"] = add("R", "retail", text)
        for s in pw["stocks"]:
            t = f"[PTT 股票板] {s['code']} {s['name']}：{pw['first']}～{pw['last']} 標題提到的有 {s['n']} 篇"
            if s["bull"] or s["bear"]:
                t += f"（其中「[標的]」文標示看多 {s['bull']} 篇、看空 {s['bear']} 篇）"
            if s["prev_per_day"] is not None and pw["base_days"]:
                t += f"；之前 {pw['base_days']} 天平均每天 {s['prev_per_day']:.1f} 篇"
            s["id"] = add("R", "retail", t, s["code"])
            by_code[s["code"]].append(s["id"])
    out["ptt"] = pw

    out["news_by_code"] = {c: ids for c, ids in by_code.items() if c in label}
    out["news_stocks"] = [{"code": c, "name": label[c], "fact_ids": ids}
                          for c, ids in sorted(out["news_by_code"].items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return out
