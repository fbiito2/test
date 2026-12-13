"""中華民國中央銀行的新聞稿：理監事聯席會議決議（利率決策與經濟、物價預測）全文，以及其他新聞稿的標題。

來源是官方 RSS https://www.cbc.gov.tw/tw/rss-302-1.xml （最新 500 則，description 是新聞稿全文的 HTML，約 2.7 MB）。
重用規定（政府網站資料開放宣告 https://www.cbc.gov.tw/tw/cp-307-36676-DE020-1.html ，2026-12-13 讀過）：
採政府資料開放授權條款－第 1 版，無償提供公眾使用，使用時要註明出處。

2026-12-13 加入：AI 在 12-12 的週報列出「央行 12 月 17 日理監事會的可能決策內容不在事實包中」這條資料缺口。
只存最近 keep_days 天的新聞稿；決議存全文，其他只存開頭一小段。"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from twanalyst import store
from twanalyst.context import Context

FEED_URL = "https://www.cbc.gov.tw/tw/rss-302-1.xml"
HOST = "www.cbc.gov.tw"
THEME = "cbc"            # articles 表的 theme 欄
DECISION_MAX = 8000      # 決議全文存進資料庫的上限（2026-09-17 那一則約 3,600 字）
LEAD_MAX = 300           # 其他新聞稿只存開頭


def kind_of(title: str) -> str:
    if "理監事聯席會議決議" in title:
        return "decision"
    if "議事錄摘要" in title:
        return "minutes"
    return "release"


def body_text(description: str) -> str:
    """新聞稿的 HTML → 純文字，每段一行；去掉開頭的「中央銀行新聞稿…發布」「(115)新聞發布第…號」「<網址：…>」。"""
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", description or "")
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    lines = [x for x in (" ".join(s.split()) for s in t.split("\n")) if x]
    skip = re.compile(r"^中央銀行新聞稿|^[(（]\d{2,3}[)）]\s*新聞發布第|^<?網址[:：]")
    return "\n".join(x for x in lines if not skip.search(x))


def parse_feed(raw: bytes | str, fetched_at: str, since: datetime | None = None) -> list[dict]:
    """RSS 2.0 → articles 表的列。since：只留這個時間之後發布的。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("RSS 含有 DOCTYPE／ENTITY 宣告，不解析")
    out = []
    for item in ET.fromstring(text).iter("item"):
        title = re.sub(r"\s+", " ", item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link.startswith("https://www.cbc.gov.tw/"):
            continue
        try:
            ts = parsedate_to_datetime((item.findtext("pubDate") or "").strip())
        except (TypeError, ValueError):
            continue
        if ts.tzinfo is None or (since is not None and ts < since):
            continue
        kind = kind_of(title)
        body = body_text(item.findtext("description") or "")
        for head in (title, title.removesuffix("新聞稿")):   # 本文第一行通常重複一次標題（決議的標題多「新聞稿」三個字）
            if head and body.startswith(head):
                body = body[len(head):].lstrip()
                break
        out.append({"theme": THEME, "url": link, "title": title,
                    "seendate": ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"), "domain": "cbc.gov.tw",
                    "language": "Chinese", "sourcecountry": "Taiwan", "fetched_at": fetched_at, "category": kind,
                    "summary": (body[:DECISION_MAX] if kind == "decision" else " ".join(body.split())[:LEAD_MAX]) or None})
    return out


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("cbc") or {}
    if not cfg.get("enabled", True):
        return 0
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    since = datetime.now(timezone.utc) - timedelta(days=int(cfg.get("keep_days", 200)))
    rows = parse_feed(ctx.http.get(FEED_URL).content, store.utcnow(), since)
    total = store.upsert_articles(ctx.conn, rows)
    ctx.conn.commit()
    n = sum(1 for r in rows if r["category"] == "decision")
    ctx.log(f"  中央銀行新聞稿：{len(rows)} 則（其中理監事會議決議 {n} 則）")
    return total
