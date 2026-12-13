"""GDACS（聯合國與歐盟執委會的全球災害警報與協調系統）：地震、熱帶氣旋（颱風）、洪水、火山、乾旱、野火的警報。

來源是官方 RSS https://www.gdacs.org/xml/rss.xml 。警報分綠、橘、紅三級；這裡只存橘色與紅色（2026-12-13 實測
191 則裡 173 則是綠色的野火）。
重用規定（RSS 裡的版權聲明，2026-12-13 讀過）：European Union，CC BY 4.0，註明出處是 GDACS 就可以重用。
GDACS 自己註明：資訊僅供參考，不應單獨作為決策依據。

2026-12-13 加入（使用者：判斷台股要用全球的各項因素，不只財經）。這是「氣候與天災」這一類。"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from twanalyst import store
from twanalyst.context import Context

FEED_URL = "https://www.gdacs.org/xml/rss.xml"
HOST = "www.gdacs.org"
THEME = "gdacs"          # articles 表的 theme 欄
LEVELS = {"green": 0, "orange": 1, "red": 2}
TYPE_LABELS = {"EQ": "地震", "TC": "熱帶氣旋", "FL": "洪水", "VO": "火山", "DR": "乾旱", "WF": "野火"}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw: bytes | str, fetched_at: str, min_level: str = "orange") -> list[dict]:
    """RSS → articles 表的列。category 是「災種:等級」（例如 TC:Orange）；summary 是「國家｜開始～結束｜說明」。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("RSS 含有 DOCTYPE／ENTITY 宣告，不解析")
    floor = LEVELS.get(str(min_level).lower(), 1)
    out = []
    for item in ET.fromstring(text).iter("item"):
        f: dict[str, str] = {}
        for child in item:
            f.setdefault(_local(child.tag).lower(), (child.text or "").strip())
        level, kind, link = f.get("alertlevel", ""), f.get("eventtype", ""), f.get("link", "")
        if LEVELS.get(level.lower(), -1) < floor or not link or not f.get("title"):
            continue
        seendate = None
        try:
            ts = parsedate_to_datetime(f.get("pubdate", ""))
            if ts.tzinfo is not None:
                seendate = ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        except (TypeError, ValueError):
            pass
        desc = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", f.get("description", ""))).split())
        span = "～".join(x[:16] for x in (f.get("fromdate", ""), f.get("todate", "")) if x)
        out.append({"theme": THEME, "url": link, "title": " ".join(html.unescape(f["title"]).split()), "seendate": seendate,
                    "domain": "gdacs.org", "language": "English", "sourcecountry": f.get("country", ""),
                    "fetched_at": fetched_at, "category": f"{kind}:{level.capitalize()}",
                    "summary": "｜".join(x for x in (f.get("country", ""), span, desc[:240]) if x) or None})
    return out


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("gdacs") or {}
    if not cfg.get("enabled", True):
        return 0
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    rows = parse_feed(ctx.http.get(FEED_URL).content, store.utcnow(), str(cfg.get("min_level", "orange")))
    total = store.upsert_articles(ctx.conn, rows)
    ctx.conn.commit()
    kinds = sorted({r["category"] for r in rows})
    ctx.log(f"  GDACS 災害警報（橘色以上）：{len(rows)} 則" + (f"（{'、'.join(kinds)}）" if kinds else ""))
    return total
