"""上市櫃公司重大訊息（公開資訊觀測站的資料，經證交所與櫃買中心的 OpenAPI 取得）。

OpenAPI 只給最近一天的公告（2026-12-11 10:40 實測：證交所給 12-10 的 134 則，櫃買給 12-09 的 58 則），
沒有歷史可以補，而且櫃買常落後一兩天才換日，所以排程和中央社一起每 2 小時收一次；同一則公告重複收到會覆蓋，不會重複。"""

from __future__ import annotations

import re

from twanalyst import store
from twanalyst.context import Context
from twanalyst.dates import parse_tw_date
from twanalyst.sources import PartialFailure

TWSE_URL = "https://openapi.twse.com.tw/v1/opendata/t187ap04_L"
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap04_O"
SUBJECT_MAX = 500   # 主旨是主鍵的一部分，太長的截斷（PostgreSQL 索引的單筆大小有上限）
BODY_MAX = 4000


def _clean(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()


def _date(v) -> str | None:
    try:
        return parse_tw_date(str(v).strip()).isoformat()
    except (TypeError, ValueError):
        return None


def parse(records: list[dict], market: str, fetched_at: str) -> list[dict]:
    """證交所與櫃買的欄位名稱不同（證交所的「主旨 」後面多一個空白）：鍵先去掉空白再取。"""
    out = []
    for raw in records or []:
        r = {str(k).strip(): v for k, v in raw.items()}
        code = _clean(r.get("公司代號") or r.get("SecuritiesCompanyCode"))
        subject = _clean(r.get("主旨"))
        ann_date = _date(r.get("發言日期"))
        if not code or not subject or not ann_date:
            continue
        t = _clean(r.get("發言時間"))
        out.append({"code": code, "ann_date": ann_date, "ann_time": t.zfill(6) if t.isdigit() else t,
                    "subject": subject[:SUBJECT_MAX], "name": _clean(r.get("公司名稱") or r.get("CompanyName")),
                    "market": market, "clause": _clean(r.get("符合條款")), "fact_date": _date(r.get("事實發生日")),
                    "body": str(r.get("說明") or "").strip()[:BODY_MAX], "fetched_at": fetched_at})
    return out


def collect(ctx: Context) -> int:
    gap = float(ctx.cfg.s("twse_tpex", "min_interval_seconds", default=1.0))
    ctx.http.set_min_interval("openapi.twse.com.tw", gap)
    ctx.http.set_min_interval("www.tpex.org.tw", gap)
    fetched_at = store.utcnow()
    total, errors, notes = 0, [], []
    for market, url in (("twse", TWSE_URL), ("tpex", TPEX_URL)):
        label = "上市" if market == "twse" else "上櫃"
        try:
            rows = parse(ctx.http.get(url, headers={"Accept": "application/json"}).json(), market, fetched_at)
        except Exception as e:
            errors.append(f"{label}：{type(e).__name__}: {str(e)[:200]}")
            continue
        total += store.upsert_announcements(ctx.conn, rows)
        days = sorted({r["ann_date"] for r in rows})
        notes.append(f"{label} {len(rows)} 則（{'、'.join(days) or '—'}）")
    ctx.conn.commit()
    ctx.log(f"  重大訊息：{'；'.join(notes) or '沒有取得'}")
    if errors:
        if not total:
            raise RuntimeError("；".join(errors))
        raise PartialFailure(total, errors)
    return total
