"""arXiv 預印本的數量：幾個科學領域 7 天裡的新論文數（算到 4 天前，見 LAG_DAYS），和之前 8 週的平均比較。

API：http://export.arxiv.org/api/query （不需要金鑰）。
使用條款（https://info.arxiv.org/help/api/tou.html ，2026-12-13 讀過）：論文的描述性中繼資料採 CC0 1.0，可以取得、
儲存、轉換與分享；每 3 秒最多 1 次請求、同時只用一條連線。這裡只取「筆數」，不存標題與摘要。

2026-12-13 加入（使用者：判斷台股要用全球的各項因素，不只財經）。這是「科學」這一類：論文數只代表研究活動的多寡，
不是突破的指標；重大的科學消息主要靠 GDELT 的科學主題與新聞標題。"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure

URL = "http://export.arxiv.org/api/query"
HOST = "export.arxiv.org"
DEFAULT_CATEGORIES = {"cs.AI": "人工智慧", "cs.RO": "機器人", "quant-ph": "量子物理",
                      "cond-mat.supr-con": "超導", "physics.plasm-ph": "電漿與核融合"}
BASE_WEEKS = 8
# 提交之後要等公告才查得到（週五下午提交的要到下週一晚上才公告）：2026-12-13 實測，直接算到昨天的 7 天，
# 五個分類全部只有之前平均的 0.64～0.92 倍——是最近幾天還沒公告，不是研究變少。所以 7 天的窗往前移 4 天。
LAG_DAYS = 4
_TOTAL = re.compile(r"<opensearch:totalResults[^>]*>\s*(\d+)\s*<")


def parse_total(xml: str) -> int:
    m = _TOTAL.search(xml or "")
    if not m:
        raise ValueError("arXiv 的回應裡沒有筆數（opensearch:totalResults）")
    return int(m.group(1))


def query_for(category: str, start: datetime, end: datetime) -> str:
    """提交時間在 [start, end) 的某個分類（時間是 GMT，格式 YYYYMMDDHHMM）。"""
    return f"cat:{category} AND submittedDate:[{start:%Y%m%d%H%M} TO {end:%Y%m%d%H%M}]"


def collect(ctx: Context) -> int:
    cfg = ctx.cfg.settings.get("arxiv") or {}
    if not cfg.get("enabled", True):
        return 0
    cats = {str(k): str(v) for k, v in (cfg.get("categories") or DEFAULT_CATEGORIES).items()}
    ctx.http.set_min_interval(HOST, float(cfg.get("min_interval_seconds", 3.2)))
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)   # 00:00 GMT：只算完整的天
    end = today - timedelta(days=LAG_DAYS)
    week = end - timedelta(days=7)
    base = week - timedelta(days=7 * BASE_WEEKS)
    day = (end - timedelta(days=1)).date().isoformat()   # 這筆資料涵蓋到哪一天
    total, errors, parts = 0, [], []
    for cat, label in cats.items():
        try:
            n7 = parse_total(ctx.http.get(URL, params={"search_query": query_for(cat, week, end), "max_results": 1}).text)
            nb = parse_total(ctx.http.get(URL, params={"search_query": query_for(cat, base, week), "max_results": 1}).text)
        except Exception as e:  # 一個分類失敗不影響其他分類
            errors.append(f"{cat}：{type(e).__name__}: {str(e)[:160]}")
            continue
        total += store.upsert_series(ctx.conn, "arxiv", f"{cat}:7d", [(day, float(n7))])
        total += store.upsert_series(ctx.conn, "arxiv", f"{cat}:base_week", [(day, nb / BASE_WEEKS)])
        ctx.conn.commit()
        parts.append(f"{label} {n7}")
    ctx.log(f"  arXiv {week:%m-%d}～{end - timedelta(days=1):%m-%d} 的新論文：{'、'.join(parts) or '沒有取得任何分類'}")
    if errors:
        if not total:
            raise RuntimeError("；".join(errors))
        raise PartialFailure(total, errors)
    return total
