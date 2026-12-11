"""GDELT DOC 2.0 API：全球新聞熱度（timelinevolraw）、語氣（timelinetone）與代表性標題（artlist）。
文件：https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/ ；限制：每 5 秒最多 1 次請求。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from twanalyst import store
from twanalyst.context import Context
from twanalyst.dates import parse_gdelt_ts
from twanalyst.http import HttpError
from twanalyst.sources import PartialFailure

URL = "https://api.gdeltproject.org/api/v2/doc/doc"
HOST = "api.gdeltproject.org"


def load_json_tolerant(raw: bytes | str, max_fixes: int = 100):
    """GDELT 偶爾回傳含非法字元的 JSON：遇到解析錯誤就把錯誤位置的字元換成空白再試（參考 gdeltdoc 套件作法）。"""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    for _ in range(max_fixes + 1):
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            if e.pos >= len(text):
                raise
            text = text[:e.pos] + " " + text[e.pos + 1:]
    raise ValueError("GDELT JSON 修正次數超過上限")


def _request(ctx: Context, query: str, mode: str, **extra) -> dict:
    params = {"query": query, "mode": mode, "format": "json", **extra}
    g = lambda key, default: ctx.cfg.s("gdelt", key, default=default)  # noqa: E731
    # 2026-12-11 實測：TCP 連線 0.2 秒，但 TLS 交握每次 9.5～9.7 秒；交握算在連線逾時裡，共用的 10 秒幾乎每次都逾時
    resp = ctx.http.get(URL, params=params, max_retries=int(g("max_retries", 2)),
                        timeout=(float(g("connect_timeout", 30)), float(g("read_timeout", 120))),
                        backoff_base=float(g("retry_wait_seconds", 30)))
    ctype = resp.headers.get("Content-Type", "")
    if "text/html" in ctype:
        # 查詢語法錯誤時 GDELT 會回 200 + text/html 的錯誤訊息
        raise ValueError(f"GDELT 查詢無效（{mode}）：{resp.text.strip()[:200]}")
    if not resp.content.strip():
        return {}
    return load_json_tolerant(resp.content)


def short_reason(e: Exception) -> str:
    """429 的回應內文是一長串固定說明、連線失敗的訊息是一長串 urllib3 細節：只留重點，
    避免塞滿報告的資料狀態表與事實包。"""
    if isinstance(e, HttpError):
        if e.status == 429:
            return "HTTP 429（GDELT 限流）"
        if e.status is None:
            m = re.match(r"連線失敗：(\w+)", e.message)
            return f"沒有回應（{m.group(1)}）" if m else "沒有回應"
    return str(e)[:300]


def complete_days(points: list[dict], today_utc: datetime) -> list[dict]:
    """去掉今天（UTC）與之後的資料點：最後一天的計數尚未完整。"""
    cutoff = today_utc.date()
    return [p for p in points if parse_gdelt_ts(p["date"]).date() < cutoff]


def parse_volraw(data: dict, today_utc: datetime) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """回傳 (count, norm) 兩個日序列。count=符合查詢的文章數，norm=當天 GDELT 監測到的文章總數。"""
    tl = data.get("timeline") or []
    if not tl:
        return [], []
    pts = complete_days(tl[0].get("data") or [], today_utc)
    counts, norms = [], []
    for p in pts:
        d = parse_gdelt_ts(p["date"]).date().isoformat()
        counts.append((d, float(p["value"])))
        if p.get("norm") is not None:
            norms.append((d, float(p["norm"])))
    return counts, norms


def parse_tone(data: dict, today_utc: datetime) -> list[tuple[str, float]]:
    tl = data.get("timeline") or []
    if not tl:
        return []
    return [(parse_gdelt_ts(p["date"]).date().isoformat(), float(p["value"]))
            for p in complete_days(tl[0].get("data") or [], today_utc)]


def parse_articles(data: dict, theme: str, fetched_at: str) -> list[dict]:
    out = []
    for a in data.get("articles") or []:
        if not a.get("url"):
            continue
        out.append({"theme": theme, "url": a["url"], "title": (a.get("title") or "").strip(),
                    "seendate": a.get("seendate"), "domain": a.get("domain"), "language": a.get("language"),
                    "sourcecountry": a.get("sourcecountry"), "fetched_at": fetched_at})
    return out


def collect(ctx: Context) -> int:
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("gdelt", "min_interval_seconds", default=6)))
    span = ctx.cfg.s("gdelt", "timeline_timespan", default="3m")
    art_span = ctx.cfg.s("gdelt", "artlist_timespan", default="7d")
    art_max = int(ctx.cfg.s("gdelt", "artlist_max", default=8))
    stop_after = int(ctx.cfg.s("gdelt", "stop_after_throttled_themes", default=2))
    now = datetime.now(timezone.utc)
    total = 0
    errors = []
    throttled = 0  # 連續因限流（429）或無回應而失敗的主題數
    themes = list(ctx.cfg.themes)
    for i, th in enumerate(themes):
        try:
            # 每一步都先寫入並 commit 再發下一個請求：不在等待網路時佔住資料庫寫入鎖，
            # 也保留已成功的部分（例如時間序列成功、標題失敗）。
            counts, norms = parse_volraw(_request(ctx, th.query, "timelinevolraw", timespan=span), now)
            total += store.upsert_series(ctx.conn, "gdelt", f"{th.key}:count", counts)
            total += store.upsert_series(ctx.conn, "gdelt", f"{th.key}:norm", norms)
            ctx.conn.commit()
            tone = parse_tone(_request(ctx, th.query, "timelinetone", timespan=span), now)
            total += store.upsert_series(ctx.conn, "gdelt", f"{th.key}:tone", tone)
            ctx.conn.commit()
            arts = parse_articles(_request(ctx, th.query, "artlist", timespan=art_span, maxrecords=str(art_max),
                                           sort="hybridrel"), th.key, store.utcnow())
            total += store.upsert_articles(ctx.conn, arts)
            ctx.conn.commit()
            ctx.log(f"  GDELT {th.key}: {len(counts)} 天、{len(arts)} 篇標題")
            throttled = 0
        except Exception as e:
            ctx.conn.rollback()
            why = short_reason(e)
            errors.append(f"{th.key}: {why}")
            ctx.log(f"  GDELT {th.key} 失敗：{why}")
            throttled = throttled + 1 if isinstance(e, HttpError) and e.status in (429, None) else 0
            rest = [t.key for t in themes[i + 1:]]
            if stop_after and throttled >= stop_after and rest:
                # 每次請求都被限流時，繼續重試只會更久；時間序列涵蓋 3 個月，下次收集會補上。
                msg = f"連續 {throttled} 個主題被 GDELT 限流或無回應，本次略過：{', '.join(rest)}"
                errors.append(msg)
                ctx.log(f"  {msg}")
                break
    if errors:
        raise PartialFailure(total, errors)
    return total
