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


class StockMatcher:
    """names：代號 → 名稱與別名。aliases：太常見、會和一般用語混淆的簡稱 → 改用來比對的全名（空清單＝不用名稱比對）。
    名稱比對時長的優先（「長榮航」不會同時算成「長榮」）；代號只比對篩選名單裡的。"""

    def __init__(self, names: dict[str, Iterable[str]], aliases: dict[str, list[str]] | None = None):
        aliases = aliases or {}
        self.codes = set(names)
        self.term_code: dict[str, str] = {}
        for code, ns in names.items():
            for n in ns:
                n = str(n or "").strip()
                if len(n) < 2:
                    continue
                for term in (aliases[n] if n in aliases else [n]):
                    term = str(term).strip()
                    if len(term) >= 2:
                        self.term_code.setdefault(term, code)
        terms = sorted(self.term_code, key=len, reverse=True)
        self._names = re.compile("|".join(re.escape(t) for t in terms)) if terms else None

    def find(self, text: str) -> list[str]:
        found: list[str] = []
        if self._names is not None:
            for m in self._names.finditer(text or ""):
                c = self.term_code[m.group(0)]
                if c not in found:
                    found.append(c)
        for m in _CODE.finditer(text or ""):
            c = m.group(1)
            if c in self.codes and c not in found and not (c.isdigit() and int(c) in YEARLIKE):
                found.append(c)
        return found


def matcher_for(conn: Connection, cfg) -> tuple[StockMatcher, dict[str, str]]:
    """篩選名單成員與追蹤標的（觀察清單、持股）的比對器，以及 代號 → 名稱。"""
    from twanalyst import universe

    names: dict[str, list[str]] = {}
    label: dict[str, str] = {}
    for m in universe.member_rows(conn):
        if m.get("name"):
            names.setdefault(m["code"], []).append(m["name"])
            label[m["code"]] = m["name"]
    for t in cfg.targets:
        names.setdefault(t.code, []).extend([t.name, *t.aliases])
        label.setdefault(t.code, t.name)
    held = {h.code for h in cfg.holdings}
    for r in conn.execute("SELECT code, name FROM securities").fetchall():  # 持股的名稱存在這裡
        if r["code"] in held and r["name"] and r["code"] not in names:
            names[r["code"]] = [r["name"]]
            label[r["code"]] = r["name"]
    aliases = {str(k): [str(x) for x in (v or [])] for k, v in (cfg.s("news", "ambiguous_names", default={}) or {}).items()}
    return StockMatcher(names, aliases), label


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
            items = "；".join(f"{r['ann_date'][5:]} {_short(r['subject'], subj_max)}"
                             + (f"（{r['count']} 則）" if r.get("count", 1) > 1 else "")
                             + (f"〔說明：{r['note']}〕" if r.get("note") else "") for r in s["items"])
            shown = sum(r.get("count", 1) for r in s["items"])
            more = f"（另有 {s['n'] - shown} 則未列）" if s["n"] > shown else ""
            s["id"] = add("B", "announcement",
                          f"[重大訊息] {s['code']} {label.get(s['code'], s['name'])}：{s['n']} 則非例行公告：{items}{more}",
                          s["code"])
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
