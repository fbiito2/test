"""官方政策聲明與全球事件的事實。

2026-12-13 加入（使用者：「我要的是由全球各情勢、政治、氣候、輿論、流行、科學等等全球的各項因數來判斷台灣股市」，
不只財經）。這裡把不是財經數字的來源整理成事實，交給 AI 在第一步判斷情境、傳導、因子展望與產業傾向時一起考慮：

  政策聲明（M 事實，cat="policy"）
    聯準會：FOMC 會後聲明全文、經濟預測（SEP）的中位數、其他貨幣政策新聞稿的標題        ← sources/fed.py
    中央銀行：理監事聯席會議決議全文、其他新聞稿的標題                                    ← sources/cbc.py
  全球事件（G 事實，cat="world"）
    地震（USGS）、災害警報（GDACS）、疫情通報（WHO）、科學預印本數量（arXiv）
      ← sources/usgs.py、gdacs.py、who.py、arxiv.py

來源從來沒有收集成功過：不產生事實，在警示裡說明（「沒有事實」不能讓 AI 讀成「沒有事件」）。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from twanalyst.config import Config
from twanalyst.sources import arxiv, gdacs, usgs
from twanalyst.store import Connection

TAIPEI = timezone(timedelta(hours=8))
STALE_DAYS = 4   # 來源超過這麼多天沒收集成功，事實裡要註明
# 中央銀行新聞稿裡例行的項目（標題含這些詞的不列進「其他新聞稿」）；可以用 settings 的 world.cbc_skip_terms 換掉
CBC_ROUTINE = ["開標結果", "標售", "定期存單", "博物館", "紀念幣", "流動準備", "交易量統計", "拆款市場", "準備貨幣", "外匯存底"]


def _ts(seendate: str | None) -> datetime | None:
    """articles.seendate（20261209T190000Z）→ datetime（UTC）。"""
    try:
        return datetime.strptime(str(seendate), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _day(seendate: str | None, tz: timezone = timezone.utc) -> str:
    t = _ts(seendate)
    return t.astimezone(tz).date().isoformat() if t else "—"


def _one_line(text: str | None) -> str:
    return " ".join(str(text or "").split())


def last_ok(conn: Connection, source: str) -> date | None:
    """這個來源最近一次收集成功（含部分成功）是哪一天（台北時間）；從來沒有就回傳 None。"""
    r = conn.execute("SELECT MAX(finished_at) AS t FROM runs WHERE source=? AND status IN ('ok','partial')",
                     (source,)).fetchone()
    if not r or not r["t"]:
        return None
    try:
        t = datetime.fromisoformat(str(r["t"]))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(TAIPEI).date()


def _freshness(collected: date, as_of: date) -> str:
    age = (as_of - collected).days
    return f"{collected.isoformat()} 收集" + (f"，注意：已經 {age} 天沒有更新" if age > STALE_DAYS else "")


def _rows(conn: Connection, theme: str, since: date | None = None) -> list[dict]:
    sql = "SELECT url, title, seendate, category, summary, sourcecountry, fetched_at FROM articles WHERE theme=?"
    args: list = [theme]
    if since is not None:
        sql += " AND seendate>=?"
        args.append(since.strftime("%Y%m%d"))
    return [dict(r) for r in conn.execute(sql + " ORDER BY seendate DESC, url", tuple(args)).fetchall()]


# ---------- 政策聲明 ----------


def policy_facts(conn: Connection, cfg: Config, as_of: date, add) -> tuple[list[dict], list[str]]:
    """回傳（報告要列的項目, 警示）。每個項目：id、source、kind、date、title、url、long（全文很長，報告要收合）。"""
    out: list[dict] = []
    warnings: list[str] = []
    wcfg = cfg.settings.get("world") or {}
    until = (as_of + timedelta(days=1)).strftime("%Y%m%d")   # 重出舊報告時不放進報告日之後才發布的東西

    # 聯準會
    rows = [r for r in _rows(conn, "fed") if (r["seendate"] or "") <= until + "T999999Z"]
    if last_ok(conn, "fed") is None:
        warnings.append("聯準會新聞稿還沒有收集成功過：這份報告沒有 FOMC 聲明與利率預測")
    statements = [r for r in rows if r["category"] == "statement" and r["summary"]]
    st = statements[0] if statements else None
    if st:
        day = _day(st["seendate"])
        age = (as_of - date.fromisoformat(day)).days
        fid = add("M", "policy", f"[聯準會] FOMC 會後聲明（{day} 發布，距報告日 {age} 天；英文原文）：{_one_line(st['summary'])}")
        out.append({"id": fid, "source": "fed", "kind": "statement", "date": day, "long": True,
                    "title": "聯準會 FOMC 會後聲明", "url": st["url"]})
    if len(statements) > 1:   # 上一次的聲明：和這一次對照，才看得出立場有沒有變
        prev = statements[1]
        day = _day(prev["seendate"])
        fid = add("M", "policy", f"[聯準會] 上一次的 FOMC 會後聲明（{day} 發布；英文原文；和最新一次對照用）：{_one_line(prev['summary'])}")
        out.append({"id": fid, "source": "fed", "kind": "statement_prev", "date": day, "long": True,
                    "title": "聯準會上一次的 FOMC 會後聲明", "url": prev["url"]})
    sep = next((r for r in rows if r["category"] == "projections" and r["summary"]), None)
    if sep:
        day = _day(sep["seendate"])
        # 單位與年份的定義照預測表頁面的註腳（2026-12-13 讀過）
        fid = add("M", "policy", f"[聯準會] 經濟預測（SEP）裡各與會者預測的中位數（{day} 發布；單位 %；GDP 成長率與通膨是各年第 4 季對前一年"
                                 f"第 4 季的變化率，失業率是各年第 4 季的平均，聯邦資金利率是各年年底的水準）：{_one_line(sep['summary'])}")
        out.append({"id": fid, "source": "fed", "kind": "projections", "date": day, "long": False,
                    "title": "聯準會經濟預測（中位數）", "url": sep["url"]})
    since = (as_of - timedelta(days=int(wcfg.get("fed_title_days", 30)))).strftime("%Y%m%d")
    shown = {r["url"] for r in statements[:2]} | ({sep["url"]} if sep else set())
    others = [r for r in rows if r["url"] not in shown and (r["seendate"] or "") >= since][:int(wcfg.get("fed_titles", 6))]
    if others:
        fid = add("M", "policy", "[聯準會] 最近 30 天其他貨幣政策新聞稿（只有標題，英文原文）："
                                 + "；".join(f"{_day(r['seendate'])[5:]} {_one_line(r['title'])}" for r in others))
        out.append({"id": fid, "source": "fed", "kind": "titles", "date": _day(others[0]["seendate"]), "long": False,
                    "title": "聯準會其他新聞稿", "url": "https://www.federalreserve.gov/newsevents/pressreleases.htm"})

    # 中央銀行
    rows = [r for r in _rows(conn, "cbc") if (r["seendate"] or "") <= until + "T999999Z"]
    if last_ok(conn, "cbc") is None:
        warnings.append("中央銀行新聞稿還沒有收集成功過：這份報告沒有理監事會議決議")
    dec = next((r for r in rows if r["category"] == "decision" and r["summary"]), None)
    if dec:
        day = _day(dec["seendate"], TAIPEI)
        age = (as_of - date.fromisoformat(day)).days
        fid = add("M", "policy", f"[中央銀行] 理監事聯席會議決議（{day} 發布，距報告日 {age} 天；新聞稿全文）：{_one_line(dec['summary'])}")
        out.append({"id": fid, "source": "cbc", "kind": "decision", "date": day, "long": True,
                    "title": "中央銀行理監事聯席會議決議", "url": dec["url"]})
    since = (as_of - timedelta(days=int(wcfg.get("cbc_title_days", 14)))).strftime("%Y%m%d")
    skip = [str(t) for t in (wcfg.get("cbc_skip_terms") if wcfg.get("cbc_skip_terms") is not None else CBC_ROUTINE)]
    others = [r for r in rows if r is not dec and (r["seendate"] or "") >= since
              and not any(t in r["title"] for t in skip)][:int(wcfg.get("cbc_titles", 10))]
    if others:
        fid = add("M", "policy", "[中央銀行] 最近 14 天的其他新聞稿（只有標題；例行的標售、開標與統計公布不列）："
                                 + "；".join(f"{_day(r['seendate'], TAIPEI)[5:]} {_one_line(r['title'])}" for r in others))
        out.append({"id": fid, "source": "cbc", "kind": "titles", "date": _day(others[0]["seendate"], TAIPEI), "long": False,
                    "title": "中央銀行其他新聞稿", "url": "https://www.cbc.gov.tw/tw/lp-302-1.html"})
    return out, warnings


# ---------- 全球事件 ----------


def _quake(r: dict, tz: timezone) -> str:
    mag, depth, alert = (str(r["summary"] or "").split("|") + ["", "", ""])[:3]
    t = _ts(r["seendate"])
    when = t.astimezone(tz).strftime("%m-%d %H:%M") if t else "—"
    s = f"{when} {_one_line(r['title'])}"
    try:
        s += f"（深度 {float(depth):.0f} 公里"
    except ValueError:
        s += "（深度不明"
    return s + (f"，PAGER 估計衝擊等級 {alert}" if alert else "") + "）"


def earthquake_fact(conn: Connection, cfg: Config, as_of: date, add) -> dict | None:
    collected = last_ok(conn, "usgs")
    if collected is None:
        return None
    ucfg = cfg.settings.get("usgs") or {}
    days = int(ucfg.get("days", 30))
    box = ucfg.get("taiwan_box") or usgs.TAIWAN_BOX
    rows = _rows(conn, usgs.THEME, as_of - timedelta(days=days))
    near = [r for r in rows if r["category"] == "taiwan"]
    world = [r for r in rows if r["category"] == "global"]
    text = (f"[USGS 地震] 最近 {days} 天（{_freshness(collected, as_of)}）：台灣周邊（北緯 {box[0]:g}～{box[1]:g} 度、"
            f"東經 {box[2]:g}～{box[3]:g} 度）規模 {float(ucfg.get('taiwan_min_magnitude', 5.0)):.1f} 以上 {len(near)} 筆")
    if near:
        text += "：" + "；".join(_quake(r, TAIPEI) for r in near[:8]) + "（台北時間）"
    text += f"。其他地區規模 {float(ucfg.get('global_min_magnitude', 6.5)):.1f} 以上 {len(world)} 筆"
    if world:
        text += "：" + "；".join(_quake(r, timezone.utc) for r in world[:8]) + "（UTC）"
    text += "。這是發生過地震的紀錄；廠房、港口或供電有沒有受影響，要看公司公告與新聞"
    return {"id": add("G", "world", text), "source": "usgs", "label": "地震（USGS）", "n": len(near) + len(world),
            "collected": collected.isoformat()}


def disaster_fact(conn: Connection, cfg: Config, as_of: date, add) -> dict | None:
    collected = last_ok(conn, "gdacs")
    if collected is None:
        return None
    rows = _rows(conn, gdacs.THEME)
    newest = max((str(r["fetched_at"] or "") for r in rows), default="")
    # 只列「最近一次收集時還在 GDACS 清單上」的警報；之前收到、現在已經下架的不列
    rows = [r for r in rows if str(r["fetched_at"] or "")[:13] == newest[:13]] if newest else []
    order = {"Red": 0, "Orange": 1}

    def key(r: dict) -> tuple:
        kind, _, level = str(r["category"] or ":").partition(":")
        return (order.get(level, 9), kind == "DR", kind)   # 紅色在前；乾旱持續好幾個月，排後面

    rows.sort(key=key)
    parts = []
    for r in rows[:12]:
        kind, _, level = str(r["category"] or ":").partition(":")
        where = str(r["summary"] or "").split("｜")[0]
        title = _one_line(r["title"])
        if len(title) > 150:   # 乾旱的標題是一長串國家：在逗號的地方截斷
            title = title[:150].rsplit(",", 1)[0].rstrip(" ,") + " 等"
        parts.append(f"{gdacs.TYPE_LABELS.get(kind, kind)}（{'紅' if level == 'Red' else '橘'}）{title}"
                     + (f"［{where}］" if where and where not in r["title"] else ""))
    text = (f"[GDACS 災害警報] 目前橘色以上的警報 {len(rows)} 則（{_freshness(collected, as_of)}；"
            "等級是 GDACS 對人道衝擊的估計，紅色最高，不是對經濟或供應鏈的估計）")
    text += ("：" + "；".join(parts) + ("；其餘略" if len(rows) > 12 else "")) if rows else "：沒有"
    return {"id": add("G", "world", text), "source": "gdacs", "label": "災害警報（GDACS）", "n": len(rows),
            "collected": collected.isoformat()}


def outbreak_fact(conn: Connection, cfg: Config, as_of: date, add) -> dict | None:
    collected = last_ok(conn, "who")
    if collected is None:
        return None
    days = int((cfg.settings.get("world") or {}).get("who_days", 30))
    rows = _rows(conn, "who")
    recent = [r for r in rows if (r["seendate"] or "") >= (as_of - timedelta(days=days)).strftime("%Y%m%d")]
    text = f"[WHO 疫情通報] 最近 {days} 天的疫情通報（Disease Outbreak News，{_freshness(collected, as_of)}；只有標題）{len(recent)} 則"
    if recent:
        text += "：" + "；".join(f"{_day(r['seendate'])[5:]} {_one_line(r['title'])}" for r in recent[:10])
    elif rows:
        text += f"；更早的最新一則是 {_day(rows[0]['seendate'])} {_one_line(rows[0]['title'])}"
    return {"id": add("G", "world", text), "source": "who", "label": "疫情通報（WHO）", "n": len(recent),
            "collected": collected.isoformat()}


def science_fact(conn: Connection, cfg: Config, as_of: date, add) -> dict | None:
    cats = {str(k): str(v) for k, v in ((cfg.settings.get("arxiv") or {}).get("categories") or arxiv.DEFAULT_CATEGORIES).items()}
    parts, day = [], ""
    for cat, label in cats.items():
        r7 = conn.execute("SELECT date, value FROM series_obs WHERE source='arxiv' AND series_id=? AND value IS NOT NULL "
                          "ORDER BY date DESC LIMIT 1", (f"{cat}:7d",)).fetchone()
        if not r7:
            continue
        rb = conn.execute("SELECT value FROM series_obs WHERE source='arxiv' AND series_id=? AND date=?",
                          (f"{cat}:base_week", r7["date"])).fetchone()
        day = max(day, r7["date"])
        s = f"{label}（{cat}）{float(r7['value']):,.0f} 篇"
        if rb and rb["value"]:
            s += f"，是之前 {arxiv.BASE_WEEKS} 週平均每週 {float(rb['value']):,.0f} 篇的 {float(r7['value']) / float(rb['value']):.2f} 倍"
        parts.append(s)
    if not parts:
        return None
    age = (as_of - date.fromisoformat(day)).days
    late = age > arxiv.LAG_DAYS + 1 + STALE_DAYS
    text = (f"[arXiv] 7 天裡新提交的預印本（算到 {day}；提交後要幾天才公告，所以不算最近 {arxiv.LAG_DAYS} 天"
            + (f"；注意：已經 {age} 天沒有更新" if late else "") + "）："
            + "；".join(parts) + "。篇數只代表研究活動的多寡，不是技術突破的指標")
    return {"id": add("G", "world", text), "source": "arxiv", "label": "科學預印本數量（arXiv）", "n": len(parts), "collected": day}


def event_facts(conn: Connection, cfg: Config, as_of: date, add) -> tuple[list[dict], list[str]]:
    out, warnings = [], []
    for name, fn in (("USGS 地震", earthquake_fact), ("GDACS 災害警報", disaster_fact), ("WHO 疫情通報", outbreak_fact),
                     ("arXiv 預印本數量", science_fact)):
        item = fn(conn, cfg, as_of, add)
        if item:
            out.append(item)
        else:
            warnings.append(f"{name}還沒有收集成功過：這份報告沒有這一項")
    return out, warnings
