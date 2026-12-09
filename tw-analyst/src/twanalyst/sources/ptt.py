"""PTT 看板「提及次數」計數器（預設關閉，見 README 的「PTT」一節）。

PTT 的 robots.txt 對一般使用者代理設定 Content-Signal: search=yes, ai-train=no, use=reference，
並明確禁止多個 AI 爬蟲。因此本模組：
- 預設關閉，需使用者在 settings 中自行開啟；
- 只讀看板「索引頁」（不讀文章內文），且有請求間隔；
- 只把「每日貼文數」與「各標的標題提及次數」寫入資料庫，不保存、也不傳送任何標題或內文給 AI。"""

from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from datetime import datetime

from twanalyst import store
from twanalyst.config import Target
from twanalyst.context import TAIPEI, Context

BASE = "https://www.ptt.cc"
HOST = "www.ptt.cc"

_ENTRY = re.compile(r'<div class="r-ent">(.*?)<div class="mark">', re.S)
_LINK = re.compile(r'<a href="/bbs/[^/]+/M\.(\d+)\.A\.[0-9A-Fa-f]+\.html">(.*?)</a>', re.S)
_PREV = re.compile(r'<a class="btn wide" href="(/bbs/[^"]+/index\d+\.html)">[^<]*上頁</a>')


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


def count_mentions(posts: list[tuple[datetime, str]], targets: list[Target]) -> tuple[Counter, dict[str, Counter]]:
    """只計算「完整涵蓋」的日期：視窗中最早那一天可能只抓到一部分，所以不計。"""
    if not posts:
        return Counter(), {}
    first_day = min(ts.date() for ts, _ in posts)
    per_day = Counter()
    mentions: dict[str, Counter] = defaultdict(Counter)
    for ts, title in posts:
        d = ts.date()
        if d <= first_day:
            continue
        per_day[d.isoformat()] += 1
        for t in targets:
            keys = {t.code, *t.aliases}
            if any(k and k in title for k in keys):
                mentions[t.code][d.isoformat()] += 1
    return per_day, mentions


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("ptt") or {}
    if not cfg.get("enabled"):
        raise RuntimeError("PTT 收集未開啟（settings: ptt.enabled=false）")
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 3)))
    board = cfg.get("board", "Stock")
    url = f"{BASE}/bbs/{board}/index.html"
    posts: list[tuple[datetime, str]] = []
    for _ in range(int(cfg.get("pages", 5))):
        page = ctx.http.get(url).text
        items, prev = parse_index(page)
        posts.extend(items)
        if not prev:
            break
        url = BASE + prev
    per_day, mentions = count_mentions(posts, ctx.cfg.targets)
    total = store.upsert_series(ctx.conn, "ptt", "posts", sorted(per_day.items()))
    for t in ctx.cfg.targets:
        rows = [(d, float(mentions.get(t.code, Counter()).get(d, 0))) for d in sorted(per_day)]
        total += store.upsert_series(ctx.conn, "ptt", f"mention:{t.code}", rows)
    ctx.conn.commit()
    ctx.log(f"  PTT {board}：{len(posts)} 篇（僅計數），完整日期 {len(per_day)} 天")
    return total
