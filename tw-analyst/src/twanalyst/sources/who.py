"""世界衛生組織（WHO）疫情通報 Disease Outbreak News：哪個國家、什麼疾病的疫情被正式通報。

API：https://www.who.int/api/news/diseaseoutbreaknews （OData，不需要金鑰）。
重用規定（https://www.who.int/about/policies/publishing/copyright ，2026-12-13 讀過）：WHO 的出版品採
CC BY-NC-SA 3.0 IGO，非商業用途可以使用，要註明出處是 WHO。這裡只存標題、日期與連結，不存內文。

2026-12-13 加入（使用者：判斷台股要用全球的各項因素，不只財經）。這是「疫情與公共衛生」這一類。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from twanalyst import store
from twanalyst.context import Context

URL = "https://www.who.int/api/news/diseaseoutbreaknews"
HOST = "www.who.int"
ITEM_URL = "https://www.who.int/emergencies/disease-outbreak-news/item"
THEME = "who"            # articles 表的 theme 欄


def parse(data: dict, fetched_at: str) -> list[dict]:
    out = []
    for v in data.get("value") or []:
        title, when = " ".join(str(v.get("Title") or "").split()), str(v.get("PublicationDate") or "")
        if not title or len(when) < 10:
            continue
        try:
            ts = datetime.fromisoformat(when.replace("Z", "+00:00"))
        except ValueError:
            continue
        ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        path = str(v.get("ItemDefaultUrl") or "")
        url = ITEM_URL + path if path.startswith("/") else f"{ITEM_URL}#{v.get('Id') or title}"
        out.append({"theme": THEME, "url": url, "title": title, "seendate": ts.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
                    "domain": "who.int", "language": "English", "sourcecountry": "", "fetched_at": fetched_at,
                    "category": "don", "summary": None})
    return out


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("who") or {}
    if not cfg.get("enabled", True):
        return 0
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 2)))
    data = ctx.http.get(URL, params={"$orderby": "PublicationDate desc", "$top": int(cfg.get("fetch", 20)),
                                     "$select": "Id,Title,PublicationDate,ItemDefaultUrl"}).json()
    since = datetime.now(timezone.utc) - timedelta(days=int(cfg.get("keep_days", 120)))
    rows = [r for r in parse(data, store.utcnow()) if r["seendate"] >= since.strftime("%Y%m%dT%H%M%SZ")]
    total = store.upsert_articles(ctx.conn, rows)
    ctx.conn.commit()
    ctx.log(f"  WHO 疫情通報：{len(rows)} 則" + (f"，最新 {rows[0]['seendate'][:8]} {rows[0]['title'][:50]}" if rows else ""))
    return total
