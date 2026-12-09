"""地緣政治風險指數（Caldara & Iacoviello, 2022, "Measuring Geopolitical Risk", AER）。
資料頁：https://www.matteoiacoviello.com/gpr.htm （CC BY 4.0，使用時須標註出處）"""

from __future__ import annotations

import io

import pandas as pd

from twanalyst import store
from twanalyst.context import Context

BASE = "https://www.matteoiacoviello.com/gpr_files/"
DAILY_FILE = "data_gpr_daily_recent.dta"
MONTHLY_FILE = "data_gpr_export.dta"
DAILY_COLS = ["GPRD", "GPRD_ACT", "GPRD_THREAT"]
MONTHLY_COLS = ["GPR", "GPRT", "GPRA", "GPRC_TWN", "GPRC_CHN", "GPRC_USA"]


def _series(df: pd.DataFrame, date_col: str, cols: list[str]) -> dict[str, list[tuple[str, float]]]:
    missing = [c for c in [date_col, *cols] if c not in df.columns]
    if missing:
        raise ValueError(f"GPR 檔案缺少欄位：{missing}")
    out: dict[str, list[tuple[str, float]]] = {}
    dates = pd.to_datetime(df[date_col]).dt.strftime("%Y-%m-%d")
    for c in cols:
        vals = pd.to_numeric(df[c], errors="coerce")
        out[c] = [(d, float(v)) for d, v in zip(dates, vals) if pd.notna(v)]
    return out


def parse_daily(df: pd.DataFrame) -> dict[str, list[tuple[str, float]]]:
    return _series(df, "date", DAILY_COLS)


def parse_monthly(df: pd.DataFrame) -> dict[str, list[tuple[str, float]]]:
    return _series(df, "month", MONTHLY_COLS)


def collect(ctx: Context) -> int:
    total = 0
    for fname, parser in ((DAILY_FILE, parse_daily), (MONTHLY_FILE, parse_monthly)):
        resp = ctx.http.get(BASE + fname)
        df = pd.read_stata(io.BytesIO(resp.content))
        for sid, rows in parser(df).items():
            total += store.upsert_series(ctx.conn, "gpr", sid, rows)
            ctx.log(f"  GPR {sid}: {len(rows)} 筆，最新 {rows[-1][0] if rows else '無'}")
    ctx.conn.commit()
    return total
