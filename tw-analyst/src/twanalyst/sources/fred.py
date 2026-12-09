"""FRED（聖路易聯邦準備銀行）公開 CSV：https://fred.stlouisfed.org/graph/fredgraph.csv?id=<代號>"""

from __future__ import annotations

import csv
import io

from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure

URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"


def parse_csv(text: str, series_id: str) -> list[tuple[str, float]]:
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header or len(header) < 2 or header[1].strip() != series_id:
        raise ValueError(f"FRED CSV 標頭不符：{header!r}（預期 observation_date,{series_id}）")
    rows = []
    for rec in reader:
        if len(rec) < 2:
            continue
        d, v = rec[0].strip(), rec[1].strip()
        if not v or v == ".":  # 缺值：新版為空字串，舊版為 "."
            continue
        rows.append((d, float(v)))
    return rows


def collect(ctx: Context) -> int:
    total = 0
    errors = []
    for s in ctx.cfg.fred_series:
        try:
            resp = ctx.http.get(URL, params={"id": s.id})
            rows = parse_csv(resp.text, s.id)
            total += store.upsert_series(ctx.conn, "fred", s.id, rows)
            ctx.conn.commit()
            ctx.log(f"  FRED {s.id}: {len(rows)} 筆，最新 {rows[-1][0] if rows else '無'}")
        except Exception as e:  # 單一序列失敗不影響其他序列
            errors.append(f"{s.id}: {e}")
    ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
