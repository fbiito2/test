"""PTT 股票板的計數器：每天幾篇、每檔股票被標題提到幾篇、「[標的]」文看多與看空各幾篇。

PTT 的 robots.txt 對一般使用者代理寫 Allow: / 與 Content-Signal: search=yes, ai-train=no, use=reference，
並禁止多個 AI 爬蟲（2026-12-11 讀過）。因此本模組：
- 只讀看板的「索引頁」（不讀文章內文），每頁之間至少隔 min_interval_seconds 秒；
- 只把計數寫進資料庫，不保存、也不把任何標題或內文交給 AI（AI 只看得到篇數）。
2026-12-11 使用者決定開啟（settings: ptt.enabled）。

每次往回讀到 lookback_hours 小時前（最多 max_pages 頁），讓前一天整天都被涵蓋；
視窗裡最早的那一天可能只讀到一部分，不計。"""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from twanalyst import store
from twanalyst.context import TAIPEI, Context
from twanalyst.news import StockMatcher, matcher_for

BASE = "https://www.ptt.cc"
HOST = "www.ptt.cc"

_ENTRY = re.compile(r'<div class="r-ent">(.*?)<div class="mark">', re.S)
_LINK = re.compile(r'<a href="/bbs/[^/]+/M\.(\d+)\.A\.[0-9A-Fa-f]+\.html">(.*?)</a>', re.S)
_PREV = re.compile(r'<a class="btn wide" href="(/bbs/[^"]+/index\d+\.html)">[^<]*上頁</a>')
_SPLIT = re.compile(r"[\s　/／,，、|｜()（）\[\]【】]+")


def parse_index(page: str) -> tuple[list[tuple[datetime, str]], str | None]:
    """回傳 ([(發文時間, 標題)], 上一頁網址)。置底文（r-list-sep 之後）與已刪除文章會略過。"""
    body = page.split('<div class="r-list-sep"></div>')[0]
    posts = []
    for block in _ENTRY.findall(body):
        m = _LINK.search(block)
        if not m:
            continue  # 已刪除的文章沒有連結
        ts = datetime.fromtimestamp(int(m.group(1)), TAIPEI)
        posts.append((ts, html.unescape(m.group(2)).strip()))
    prev = _PREV.search(page)
    return posts, (prev.group(1) if prev else None)


def stance(title: str) -> str | None:
    """「[標的]」文（不含回文）標題裡單獨寫「多」或「空」的方向；兩個都有或都沒有就不算。"""
    t = title.strip()
    if not t.startswith("[標的]"):
        return None
    tokens = set(_SPLIT.split(t[4:]))
    bull, bear = "多" in tokens, "空" in tokens
    if bull == bear:
        return None
    return "bull" if bull else "bear"


def count_mentions(posts: list[tuple[datetime, str]], matcher: StockMatcher
                   ) -> tuple[Counter, dict[str, Counter], dict[str, Counter], dict[str, Counter]]:
    """回傳（每日篇數, 代號→每日提到篇數, 代號→每日看多篇數, 代號→每日看空篇數）。
    只計算「完整涵蓋」的日期：視窗中最早那一天可能只抓到一部分，所以不計。"""
    if not posts:
        return Counter(), {}, {}, {}
    first_day = min(ts.date() for ts, _ in posts)
    per_day = Counter()
    mentions: dict[str, Counter] = defaultdict(Counter)
    bull: dict[str, Counter] = defaultdict(Counter)
    bear: dict[str, Counter] = defaultdict(Counter)
    for ts, title in posts:
        d = ts.date()
        if d <= first_day:
            continue
        day = d.isoformat()
        per_day[day] += 1
        codes = matcher.find(title)
        for c in codes:
            mentions[c][day] += 1
        s = stance(title)
        if s and codes:
            (bull if s == "bull" else bear)[codes[0]][day] += 1   # 標的文的第一檔才是標的
    return per_day, mentions, bull, bear


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("ptt") or {}
    if not cfg.get("enabled"):
        raise RuntimeError("PTT 收集未開啟（settings: ptt.enabled=false）")
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 3)))
    board = cfg.get("board", "Stock")
    lookback = timedelta(hours=float(cfg.get("lookback_hours", 36)))
    max_pages = int(cfg.get("max_pages", 40))
    stop_at = datetime.now(TAIPEI) - lookback
    url: str | None = f"{BASE}/bbs/{board}/index.html"
    posts: list[tuple[datetime, str]] = []
    pages = 0
    while url and pages < max_pages:
        page = ctx.http.get(url).text
        pages += 1
        items, prev = parse_index(page)
        posts.extend(items)
        if items and min(ts for ts, _ in items) < stop_at:
            break
        url = BASE + prev if prev else None
    matcher, _ = matcher_for(ctx.conn, ctx.cfg)
    per_day, mentions, bull, bear = count_mentions(posts, matcher)
    days = sorted(per_day)
    if days:
        # 這次完整讀到的日子以這次為準：先清掉舊的逐檔計數（比對規則改過、或上次那天還沒過完時，
        # 舊的「有提到」紀錄不會因為這次沒提到而留著）
        ctx.conn.execute("DELETE FROM series_obs WHERE source='ptt' AND date>=? AND date<=? AND "
                         "(series_id LIKE 'mention:%' OR series_id LIKE 'bull:%' OR series_id LIKE 'bear:%')",
                         (days[0], days[-1]))
    total = store.upsert_series(ctx.conn, "ptt", "posts", [(d, float(per_day[d])) for d in days])
    tracked = {t.code for t in ctx.cfg.targets}
    for code in sorted(set(mentions) | tracked):
        c = mentions.get(code, Counter())
        # 追蹤標的每天都存（沒提到就是 0）；其他股票只存有提到的日子，查詢時沒有資料＝0
        rows = [(d, float(c.get(d, 0))) for d in days] if code in tracked else sorted((d, float(v)) for d, v in c.items())
        total += store.upsert_series(ctx.conn, "ptt", f"mention:{code}", rows)
    for kind, data in (("bull", bull), ("bear", bear)):
        for code, c in data.items():
            total += store.upsert_series(ctx.conn, "ptt", f"{kind}:{code}", sorted((d, float(v)) for d, v in c.items()))
    ctx.conn.commit()
    ctx.log(f"  PTT {board}：讀了 {pages} 頁、{len(posts)} 篇（只存計數）；完整日期 {days[0] if days else '—'}～"
            f"{days[-1] if days else '—'}，提到篩選名單股票的 {len(mentions)} 檔")
    return total
