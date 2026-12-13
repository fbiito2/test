"""Polymarket 預測市場（公開 Gamma API，不需金鑰）。只收「是/否」二元市場，Yes 價格視為市場隱含機率。
文件：https://docs.polymarket.com/"""

from __future__ import annotations

import json

from twanalyst import store
from twanalyst.context import Context
from twanalyst.dates import to_float
from twanalyst.sources import PartialFailure

BASE = "https://gamma-api.polymarket.com"


def _json_list(value) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip().startswith("["):
        return json.loads(value)
    return []


def binary_markets(event: dict, min_volume: float, query: str, now_iso: str) -> list[dict]:
    """從事件中挑出仍在交易、成交量足夠的 Yes/No 市場。"""
    if event.get("closed") or not event.get("active", True):
        return []
    out = []
    for m in event.get("markets") or []:
        if m.get("closed") or not m.get("active", False):
            continue
        outcomes = _json_list(m.get("outcomes"))
        prices = _json_list(m.get("outcomePrices"))
        if [str(o).strip().lower() for o in outcomes] != ["yes", "no"] or len(prices) != 2:
            continue
        prob = to_float(prices[0])
        vol = to_float(m.get("volumeNum")) or to_float(m.get("volume")) or 0.0
        if prob is None or vol < min_volume:
            continue
        out.append({
            "market_id": str(m.get("id")), "event_slug": event.get("slug"), "event_title": event.get("title"),
            "question": m.get("question"), "end_date": (m.get("endDate") or "")[:10] or None,
            "volume": vol, "prob_yes": prob, "one_week_change": to_float(m.get("oneWeekPriceChange")),
            "updated_at": now_iso, "query": query, "active": 1,
        })
    return out


def pick_event_markets(markets: list[dict], per_event: int, min_bucket_prob: float = 0.01) -> list[dict]:
    """同一事件有多個市場時（例如「2026 年降息幾次」的各個選項），略過機率低於 1% 的選項
    （通常只是最低價位，沒有資訊），再依成交量只留前 per_event 個，避免單一事件佔滿名額。"""
    if len(markets) > 1:
        markets = [m for m in markets if m["prob_yes"] >= min_bucket_prob]
    return sorted(markets, key=lambda m: m["volume"], reverse=True)[:per_event]


def collect(ctx: Context) -> int:
    pm = ctx.cfg.settings.get("polymarket") or {}
    min_vol = float(pm.get("min_volume", 0))
    per_query = int(pm.get("max_markets_per_query", 6))
    per_event = int(pm.get("max_markets_per_event", 2))
    now_iso = store.utcnow()
    today = ctx.today.isoformat()
    found: dict[str, dict] = {}
    errors = []

    blocked = 0
    for q in pm.get("queries") or []:
        try:
            # 最多重試 1 次：被 DNS 封鎖時每個搜尋詞照預設重試 4 次（共等 75 秒），五個搜尋詞要白等 6 分鐘
            data = ctx.http.get(f"{BASE}/public-search", params={"q": q}, max_retries=1).json()
            ms = []
            for ev in data.get("events") or []:
                ms.extend(pick_event_markets(binary_markets(ev, min_vol, q, now_iso), per_event))
            ms.sort(key=lambda m: m["volume"], reverse=True)
            for m in ms[:per_query]:
                found.setdefault(m["market_id"], m)
        except Exception as e:
            if "self-signed certificate" in str(e):
                # 2026-12-13 查到：台灣的 DNS（RPZ）把這個網域導到封鎖頁，對方拿出來的是自簽憑證 rpz10-landing。
                # 這是刻意的封鎖，不繞過；訊息寫清楚原因，不要留一長串看不懂的 SSL 錯誤
                blocked += 1
                errors.append(f"搜尋 {q!r}：連到的是 DNS 封鎖頁（台灣的網路封鎖了 Polymarket 的 API），收不到")
            else:
                errors.append(f"搜尋 {q!r}: {e}")
    if blocked and not found:
        # 全部被擋：之前收到的市場標成非活躍（機率已經是舊的，不能再當成現在的數字交給 AI），然後把原因講清楚
        ctx.conn.execute("UPDATE pm_markets SET active=0")
        ctx.conn.commit()
        raise RuntimeError("在這條網路上收不到：DNS 把 gamma-api.polymarket.com 導到封鎖頁（台灣的 DNS RPZ）。"
                           "不是程式或設定的問題，程式不繞過封鎖")

    for slug in pm.get("pinned_event_slugs") or []:
        try:
            ev = ctx.http.get(f"{BASE}/events/slug/{slug}").json()
            for m in binary_markets(ev, 0.0, f"pinned:{slug}", now_iso):
                found[m["market_id"]] = m
        except Exception as e:
            errors.append(f"事件 {slug}: {e}")

    # 先把舊市場標成非活躍，再寫入本次仍在交易的市場
    ctx.conn.execute("UPDATE pm_markets SET active=0")
    rows = list(found.values())
    total = store.upsert_pm_markets(ctx.conn, rows)
    for m in rows:
        total += store.upsert_series(ctx.conn, "polymarket", m["market_id"], [(today, m["prob_yes"])])
    ctx.conn.commit()
    ctx.log(f"  Polymarket：{len(rows)} 個市場")
    if errors:
        raise PartialFailure(total, errors)
    return total
