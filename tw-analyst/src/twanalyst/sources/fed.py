"""美國聯準會（Federal Reserve Board）的貨幣政策新聞稿：FOMC 會後聲明全文、經濟預測（SEP）的中位數、其他新聞稿的標題。

來源是官方 RSS https://www.federalreserve.gov/feeds/press_monetary.xml （只有最新 15 則）。
重用規定（https://www.federalreserve.gov/disclaimer.htm ，2026-12-13 讀過）：理事會網站上的資訊屬於公有領域，
可以不經許可複製與散布，引用時請註明出處是 Federal Reserve Board。

2026-12-13 加入：AI 在 12-12 的週報列出「沒有聯準會會議聲明、點陣圖與後續升息路徑資訊」這條資料缺口。
聲明與預測表都只在第一次看到時抓一次（存在 articles 表的 summary），之後不重抓。"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure

FEED_URL = "https://www.federalreserve.gov/feeds/press_monetary.xml"
HOST = "www.federalreserve.gov"
SITE = "https://www.federalreserve.gov"
THEME = "fed"            # articles 表的 theme 欄
STATEMENT_MAX = 6000     # 聲明全文存進資料庫的上限（實際約 1,000～3,500 字元）
# 預測表的列名 → 事實裡用的中文名稱
SEP_ROWS = {"federal funds rate": "聯邦資金利率", "change in real gdp": "實質 GDP 成長率", "unemployment rate": "失業率",
            "pce inflation": "PCE 通膨", "core pce inflation": "核心 PCE 通膨"}


def kind_of(title: str) -> str:
    t = title.lower()
    if "fomc statement" in t:
        return "statement"
    if "economic projections" in t:
        return "projections"
    if t.startswith("minutes of the federal open market committee"):
        return "minutes"
    return "other"


def parse_feed(raw: bytes | str, fetched_at: str) -> list[dict]:
    """RSS 2.0 → articles 表的列（summary 先留空，聲明與預測表另外抓）。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("RSS 含有 DOCTYPE／ENTITY 宣告，不解析")
    out = []
    for item in ET.fromstring(text).iter("item"):
        title = re.sub(r"\s+", " ", html.unescape(item.findtext("title") or "")).strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link.startswith(SITE + "/"):
            continue
        seendate = None
        try:
            ts = parsedate_to_datetime((item.findtext("pubDate") or "").strip())
            if ts.tzinfo is not None:
                seendate = ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        except (TypeError, ValueError):
            pass
        out.append({"theme": THEME, "url": link, "title": title, "seendate": seendate, "domain": "federalreserve.gov",
                    "language": "English", "sourcecountry": "United States", "fetched_at": fetched_at,
                    "category": kind_of(title), "summary": None})
    return out


def _lines(fragment: str) -> list[str]:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", fragment)
    t = re.sub(r"(?is)<!--.*?-->", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", t)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return [x for x in (" ".join(s.split()) for s in t.split("\n")) if x]


def parse_statement(page: str) -> str:
    """新聞稿頁面 → 聲明本文。本文在 <div id="article"> 裡：「For release at …」之後、「For media inquiries」之前。"""
    m = re.search(r'(?is)<div id="article">(.*)', page)
    lines = _lines(m.group(1) if m else page)
    start = next((i for i, x in enumerate(lines) if x.lower().startswith("for release")), -1)
    stop = next((i for i, x in enumerate(lines) if i > start and re.match(r"(?i)for media inquiries|implementation note|last update", x)),
                len(lines))
    body = [x for x in lines[start + 1:stop] if x not in ("Share", "-->") and len(x) > 3]
    if start < 0 or not body:
        raise ValueError("新聞稿頁面的格式變了：找不到聲明本文")
    return "\n".join(body)[:STATEMENT_MAX]


def projections_link(page: str) -> str | None:
    """經濟預測的新聞稿頁面 → 預測表（HTML 版）的網址。"""
    m = re.search(r'href="([^"]*fomcprojtabl\d{8}\.htm)"', page)
    if not m:
        return None
    return m.group(1) if m.group(1).startswith("http") else SITE + m.group(1)


def parse_projections(page: str) -> dict:
    """預測表頁面的第一張表 → {"columns": ["2026", …, "Longer run"], "rows": [{"key", "label", "median": […],
    "prev": […] 或 None, "prev_label": "September projection"}]}。只取每一列最前面的「中位數」那幾欄。"""
    table = re.search(r"(?is)<table.*?</table>", page)
    if not table:
        raise ValueError("預測表頁面沒有表格")
    rows = [[" ".join(c.split()) for c in (html.unescape(re.sub(r"<[^>]+>", " ", cell))
                                           for cell in re.findall(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>", r))]
            for r in re.findall(r"(?is)<tr.*?</tr>", table.group(0))]
    head = next((r for r in rows if r and re.fullmatch(r"20\d\d", r[0])), None)
    if not head:
        raise ValueError("預測表的格式變了：找不到年份那一列")
    cols = []
    for c in head:  # 年份列是「中位數」「集中趨勢」「全距」三組各重複一次：只取第一組
        if c in cols:
            break
        cols.append(c)
    out = []
    for i, r in enumerate(rows):
        if not r:
            continue
        key = re.sub(r"\s*\d+$", "", r[0]).strip().lower()   # 列名後面的註腳編號（Core PCE inflation 4）去掉
        if key not in SEP_ROWS or len(r) < 1 + len(cols):
            continue
        nxt = rows[i + 1] if i + 1 < len(rows) else []
        prev = nxt[1:1 + len(cols)] if nxt and nxt[0].lower().endswith("projection") and len(nxt) >= 1 + len(cols) else None
        out.append({"key": key, "label": SEP_ROWS[key], "median": r[1:1 + len(cols)], "prev": prev,
                    "prev_label": nxt[0] if prev else None})
    if not out:
        raise ValueError("預測表的格式變了：找不到任何一列中位數")
    return {"columns": cols, "rows": out}


def projections_text(p: dict) -> str:
    """存進 summary、之後直接放進事實的文字（中文欄名，數字照官方表格）。"""
    cols = ["長期" if c.lower() == "longer run" else c for c in p["columns"]]

    def series(vals) -> str:
        return "、".join(f"{c} {v}" for c, v in zip(cols, vals) if v)

    parts = []
    for r in sorted(p["rows"], key=lambda r: list(SEP_ROWS).index(r["key"])):
        s = f"{r['label']}：{series(r['median'])}"
        if r.get("prev"):
            s += f"（上次預測：{series(r['prev'])}）"
        parts.append(s)
    return "；".join(parts)


def _have(ctx: Context) -> set[str]:
    """已經抓過本文的新聞稿網址（summary 有內容）。"""
    return {r["url"] for r in ctx.conn.execute(
        "SELECT url FROM articles WHERE theme=? AND summary IS NOT NULL AND summary<>''", (THEME,)).fetchall()}


def _page(ctx: Context, url: str) -> str:
    """網頁是 UTF-8，但回應的 Content-Type 只寫 text/html、沒寫編碼：requests 會當成 ISO-8859-1
    （2026-12-13 實測，聲明裡「1/4 percentage point」中間的窄空格變成亂碼），所以自己用 UTF-8 解。"""
    return ctx.http.get(url).content.decode("utf-8-sig", errors="replace")


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("fed") or {}
    if not cfg.get("enabled", True):
        return 0
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    rows = parse_feed(ctx.http.get(FEED_URL).content, store.utcnow())
    have = _have(ctx)
    errors = []
    for r in rows:
        if r["url"] in have or r["category"] not in ("statement", "projections"):
            continue
        try:
            page = _page(ctx, r["url"])
            if r["category"] == "statement":
                r["summary"] = parse_statement(page)
            else:
                link = projections_link(page)
                if not link:
                    raise ValueError("新聞稿頁面沒有預測表的連結")
                r["summary"] = projections_text(parse_projections(_page(ctx, link)))
        except Exception as e:  # 一則抓不到或格式變了：標題照存，下次收集再試
            errors.append(f"{r['title'][:50]}：{type(e).__name__}: {str(e)[:160]}")
    total = store.upsert_articles(ctx.conn, rows)
    ctx.conn.commit()
    n_body = sum(1 for r in rows if r["summary"])
    ctx.log(f"  聯準會新聞稿：{len(rows)} 則" + (f"，新抓 {n_body} 則本文" if n_body else ""))
    if errors:
        raise PartialFailure(total, errors)
    return total
