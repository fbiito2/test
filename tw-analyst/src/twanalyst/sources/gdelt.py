"""GDELT DOC 2.0 API：全球新聞熱度（timelinevolraw）、語氣（timelinetone）與代表性標題（artlist）。
文件：https://blog.gdeltproject.org/gdelt-doc-2-0-api-debuts/ ；限制：每 5 秒最多 1 次請求。這個 API 沒有金鑰或 token。
實際上大部分請求會被回 429（2026-12-13 實測 12 個只過 2 個；12-13～12-21 共 2,751 次過 514 個，每天都是 16～20%），
所以每次收集只收得到一部分：collect() 每次從最久沒更新的接著收、被擋的等一下再試，排程每 2 小時收一次
（見 pending_units 與 collect）。每個成功的請求在 fetch_log 表記一列（什麼時候、那一輪的第幾次請求）。"""

from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timedelta, timezone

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
    # 每個請求只試一次（max_retries 預設 0）：被限流的請求由 collect() 排到後面、等一下再試，不在這裡原地重試
    resp = ctx.http.get(URL, params=params, max_retries=int(g("max_retries", 0)),
                        timeout=(float(g("connect_timeout", 30)), float(g("read_timeout", 120))),
                        backoff_base=float(g("retry_wait_seconds", 15)))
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


KINDS = ("volraw", "artlist", "tone")   # 每個主題要收的三種資料，各是一個請求；同樣久沒更新時照這個順序收
KIND_LABEL = {"volraw": "新聞量", "artlist": "標題", "tone": "語氣"}
TONE_EVERY_DAYS = 3   # 語氣幾天收一次


def _when(ts: str) -> datetime:
    t = datetime.fromisoformat(ts)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def pending_units(conn, themes: list, today_utc: datetime, recheck_hours: float = 6.0) -> list[tuple]:
    """這次要收的（主題, 種類），最久沒更新的排最前面；今天已經收到的不重收。順序是固定的，沒有用亂數。

    2026-12-13 之前每次都從第一個主題開始、連續被限流就停。GDELT 大約每 5 個請求只放行 1 個（其餘回 429），
    所以排在後面的主題永遠輪不到：10 個主題裡 7 個從來沒有資料，使用者的全球新聞幾乎沒有被分析到。
    現在每次從最久沒更新的接著收；一樣久的先收新聞量、再收標題、最後收語氣。

    2026-12-21：「收到了沒有」原本只看資料庫裡的資料到哪一天（新聞量要有昨天的）。12-18、12-19（UTC）兩天 GDELT 回的
    新聞量序列一整天都沒有前一天，所以 20 個新聞量收到了也不算、每一輪都排在最前面重問：兩天頭 23 輪 174 個成功的請求裡
    118 個是白問的（看 runs 表：每個成功寫 140 筆的就是新聞量，收到之後下一輪的「要收」又加回來），標題與語氣被擠到
    當天最後幾輪才收齊。現在今天收到過的（fetch_log）就先不排進來；今天該收的都收完了，才回頭重問資料還落後的，
    而且同一個至少隔 recheck_hours 小時（0＝當天不重問）。還是要回頭問，是因為 12-15 那天前一天的新聞量是
    UTC 03:00 之後、05:00 之前才出現的（那天頭兩輪有 15 個也是白問，第三輪起就算數了）。"""
    series_last = {r["series_id"]: r["d"] or "" for r in conn.execute(
        "SELECT series_id, MAX(date) AS d FROM series_obs WHERE source='gdelt' GROUP BY series_id").fetchall()}
    art_last = {r["theme"]: str(r["t"] or "")[:10] for r in conn.execute(
        "SELECT theme, MAX(fetched_at) AS t FROM articles GROUP BY theme").fetchall()}
    got_at = store.last_fetches(conn, "gdelt")
    day = today_utc.date()
    # 夠新就不收：標題要今天收過；新聞量要有昨天的（時間序列只到昨天，今天的還不完整）；
    # 語氣變得慢、報告看的是 7 天平均，3 天收一次就夠——每天能成功的請求有限，省下來給新聞量和標題
    fresh = {"artlist": day.isoformat(), "volraw": (day - timedelta(days=1)).isoformat(),
             "tone": (day - timedelta(days=TONE_EVERY_DAYS)).isoformat()}
    last_of = {"volraw": lambda key: series_last.get(f"{key}:count", ""),
               "artlist": lambda key: art_last.get(key, ""),
               "tone": lambda key: series_last.get(f"{key}:tone", "")}
    recheck_before = today_utc - timedelta(hours=recheck_hours) if recheck_hours else None
    units, behind = [], []
    for i, th in enumerate(themes):
        for k, kind in enumerate(KINDS):
            last = last_of[kind](th.key)
            if last >= fresh[kind]:
                continue
            got = got_at.get(f"{th.key}:{kind}", "")
            if got[:10] >= day.isoformat():
                # 今天收到過，但 GDELT 給的資料還沒到該有的那一天：先不問，隔夠久的留到最後
                if recheck_before is not None and _when(got) <= recheck_before:
                    behind.append((got, k, i, th, kind))
                continue
            units.append((last, k, i, th, kind))
    chosen = units or behind    # 今天該收的都收完了，才回頭重問資料還落後的（最久沒問的先）
    chosen.sort(key=lambda u: u[:3])
    return [(th, kind) for _, _, _, th, kind in chosen]


def _fetch(ctx: Context, th, kind: str, now: datetime, span: str, art_span: str, art_max: int) -> tuple[int, str]:
    """收一個（主題, 種類）並寫進資料庫；回傳（寫入筆數, 給紀錄看的大小）。"""
    if kind == "volraw":
        counts, norms = parse_volraw(_request(ctx, th.query, "timelinevolraw", timespan=span), now)
        rows = store.upsert_series(ctx.conn, "gdelt", f"{th.key}:count", counts)
        rows += store.upsert_series(ctx.conn, "gdelt", f"{th.key}:norm", norms)
        return rows, f"{len(counts)} 天"
    if kind == "tone":
        tone = parse_tone(_request(ctx, th.query, "timelinetone", timespan=span), now)
        return store.upsert_series(ctx.conn, "gdelt", f"{th.key}:tone", tone), f"{len(tone)} 天"
    arts = parse_articles(_request(ctx, th.query, "artlist", timespan=art_span, maxrecords=str(art_max),
                                   sort="hybridrel"), th.key, store.utcnow())
    return store.upsert_articles(ctx.conn, arts), f"{len(arts)} 篇"


def collect(ctx: Context) -> int:
    """每個請求只試一次；被限流（429）或沒有回應的排到最後面，等一下再試，一直到這次的時間上限。

    2026-12-13 實測（12 個請求只成功 2 個，隔 6、30、60 秒再試都一樣會被擋，隔了十幾個小時的第一個請求也被擋）：
    能不能過和隔多久沒有看得出來的關係，所以不在同一個請求上愈等愈久，改成照 GDELT 自己要求的間隔
    （每 5 秒最多 1 次，這裡更慢）一直試到時間上限，成功幾個算幾個，沒收到的下次接著收。

    2026-12-21（看 12-13～12-21 的紀錄）：唯一看得出和間隔有關的是「成功之後緊接著送的那個」幾乎都被擋——同一輪裡
    相鄰兩個成功的標題請求 89 對，緊接著就過的只有 2 對（照其他請求約兩成的過關率應該有十幾對），中間被擋 1 個才過的
    有 13 對。原因在送出的時機：min_interval_seconds 是從上一個請求「送出」起算，而一個請求本身就要十秒上下，所以成功後
    下一個等於馬上送出；被擋之後則會先等 retry_wait_seconds。現在成功後也從收到回應起等 success_wait_seconds 再送。
    要等多久才夠沒有量過（只知道馬上送不行、隔約 25 秒可以），先照 GDELT 要求的間隔；每個成功的請求在 fetch_log
    記下是那一輪的第幾次請求，看連號的比例就知道有沒有用。"""
    g = lambda key, default: ctx.cfg.s("gdelt", key, default=default)  # noqa: E731
    ctx.http.set_min_interval(HOST, float(g("min_interval_seconds", 6)))
    span, art_span, art_max = g("timeline_timespan", "3m"), g("artlist_timespan", "7d"), int(g("artlist_max", 8))
    minutes = float(g("max_minutes", 20))
    wait = float(g("retry_wait_seconds", 15))
    success_wait = float(g("success_wait_seconds", 6))
    stop_after = int(g("stop_after_failures", 12))
    now = datetime.now(timezone.utc)
    run_at = now.replace(microsecond=0).isoformat()
    queue = deque(pending_units(ctx.conn, list(ctx.cfg.themes), now, float(g("recheck_hours", 6))))
    planned = len(queue)
    if not planned:
        ctx.log("  GDELT：今天的都收過了")
        return 0
    max_attempts = max(planned * 6, 30)   # 保險：時間上限與連續失敗上限都設成 0 時也不會無限試下去
    started = ctx.http.clock()
    total = attempts = streak = 0
    got: list[str] = []
    errors: list[str] = []      # 不是限流的錯誤（例如查詢無效）：這次不再試
    why_stopped = ""
    while queue:
        if minutes and ctx.http.clock() - started >= minutes * 60:
            why_stopped = f"到了這次的時間上限 {minutes:g} 分鐘"
            break
        if attempts >= max_attempts:
            why_stopped = f"試了 {attempts} 次"
            break
        th, kind = queue.popleft()
        attempts += 1
        try:
            # 每個請求成功就先寫入並 commit：不在等待網路時佔住資料庫寫入鎖，中途停下來也保留已經收到的部分。
            rows, size = _fetch(ctx, th, kind, now, span, art_span, art_max)
            store.log_fetch(ctx.conn, "gdelt", f"{th.key}:{kind}", run_at, attempts, rows)
            ctx.conn.commit()
        except Exception as e:
            ctx.conn.rollback()
            why = short_reason(e)
            if not (isinstance(e, HttpError) and e.status in (429, None)):
                errors.append(f"{th.key}（{KIND_LABEL[kind]}）: {why}")
                ctx.log(f"  GDELT {th.key} {KIND_LABEL[kind]}失敗：{why}")
                streak = 0
                continue
            queue.append((th, kind))
            streak += 1
            if stop_after and streak >= stop_after:
                why_stopped = f"連續 {streak} 次被限流或沒有回應"
                break
            ctx.http.sleep(wait)
            continue
        total += rows
        streak = 0
        got.append(f"{th.key} {KIND_LABEL[kind]}")
        ctx.log(f"  GDELT {th.key} {KIND_LABEL[kind]}：{size}（第 {attempts} 次請求）")
        if queue and success_wait:
            ctx.http.sleep(success_wait)
    left = len(queue)
    summary = f"要收 {planned} 個請求，試了 {attempts} 次，收到 {len(got)} 個"
    if left:
        summary += f"，還有 {left} 個沒收到（{why_stopped or '被限流'}），下次從最久沒更新的接著收"
    ctx.log(f"  GDELT：{summary}")
    if left or errors:
        raise PartialFailure(total, errors + ([summary] if left else []))
    return total
