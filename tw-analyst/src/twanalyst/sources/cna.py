"""中央社（中央通訊社）即時新聞 RSS：標題、導言、連結、發布時間。

使用規範（https://www.cna.com.tw/about/rss.aspx ，2026-12-11 讀過）：個人、非營利、非商業用途可以使用；
要註明「中央通訊社」、不可刪除電頭；RSS 只提供標題、導言與連結，引用全文要另外取得授權。
所以這裡只存 RSS 本來就提供的標題、導言、連結與時間，不抓文章內文；報告列出標題時註明出處。
中央社 robots.txt 對一般使用者代理寫 Content-signal: search=yes, ai-input=yes, ai-train=no
（可以交給 AI 分析，不可以拿來訓練模型）。

每個分類的 RSS 只有最新 20 則（2026-12-11 實測：財經約涵蓋 11～13 小時、國際 4.7～6.5 小時），
所以排程每 2 小時收一次；收過的存在資料庫裡，報告用最近 7 天的。"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure

FEED_URL = "https://feeds.feedburner.com/rsscna/{feed}"
HOST = "feeds.feedburner.com"
THEME = "cna"   # articles 表的 theme 欄
# lifehealth（生活醫藥：天氣、健康、疫情）是 2026-12-13 加的：使用者要氣候、疫情等不是財經的因素
DEFAULT_FEEDS = ["finance", "technology", "intworld", "mainland", "politics", "lifehealth"]
FEED_LABELS = {"finance": "產經", "technology": "科技", "intworld": "國際", "mainland": "兩岸", "politics": "政治",
               "lifehealth": "生活醫藥"}


def parse_feed(raw: bytes | str, feed: str, fetched_at: str) -> list[dict]:
    """RSS 2.0 → articles 表的列。seendate 和 GDELT 一樣用 UTC 的 YYYYMMDDTHHMMSSZ。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("RSS 含有 DOCTYPE／ENTITY 宣告，不解析")
    root = ET.fromstring(text)
    out = []
    for item in root.iter("item"):
        title = re.sub(r"\s+", " ", item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link.startswith("https://www.cna.com.tw/"):
            continue
        seendate = None
        try:
            ts = parsedate_to_datetime((item.findtext("pubDate") or "").strip())
            if ts.tzinfo is not None:
                seendate = ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        except (TypeError, ValueError):
            pass
        lead = re.sub(r"\s+", " ", html.unescape(item.findtext("description") or "")).strip()
        out.append({"theme": THEME, "url": link, "title": title, "seendate": seendate, "domain": "cna.com.tw",
                    "language": "Chinese", "sourcecountry": "Taiwan", "fetched_at": fetched_at,
                    "category": feed, "summary": lead[:600] or None})
    return out


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("cna") or {}
    feeds = [str(f) for f in (cfg.get("feeds") or DEFAULT_FEEDS)]
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    fetched_at = store.utcnow()
    total, errors, counts = 0, [], []
    for feed in feeds:
        try:
            rows = parse_feed(ctx.http.get(FEED_URL.format(feed=feed)).content, feed, fetched_at)
        except Exception as e:  # 一個分類失敗不影響其他分類
            errors.append(f"{FEED_LABELS.get(feed, feed)}：{type(e).__name__}: {str(e)[:200]}")
            continue
        total += store.upsert_articles(ctx.conn, rows)
        counts.append(f"{FEED_LABELS.get(feed, feed)} {len(rows)}")
    ctx.conn.commit()
    ctx.log(f"  中央社 RSS：{'、'.join(counts) or '沒有取得任何分類'}")
    if errors:
        if not total:
            raise RuntimeError("；".join(errors))
        raise PartialFailure(total, errors)
    return total
