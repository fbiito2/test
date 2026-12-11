"""NOAA 氣候預測中心的聖嬰指數 ONI（Oceanic Niño Index）：Niño 3.4 海域海溫距平的三個月移動平均（°C），1950 年起。
NOAA 的定義：ONI ≥ +0.5 是聖嬰（El Niño）狀態、≤ −0.5 是反聖嬰（La Niña）狀態。

檔案每一列是「季 年 平均海溫 距平」，例如「SON 2026 29.44 2.73」＝2026 年 9～11 月。年份是季的中間月份所屬的年
（DJF 1950＝1949/12～1950/02，NDJ 2025＝2025/11～2026/01）。
日期：存在「季的最後一個月的下一個月 1 日」（SON 2026 → 2026-12-01），要等那個月的海溫量完才算得出來。"""

from __future__ import annotations

import re
from datetime import date

from twanalyst import store
from twanalyst.context import Context

URL = "https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt"
SEASONS = ["DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ", "JJA", "JAS", "ASO", "SON", "OND", "NDJ"]  # 中間月份 1～12 月
_LINE = re.compile(r"^\s*([A-Z]{3})\s+(\d{4})\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*$")


def stored_date(season: str, year: int) -> str:
    center = SEASONS.index(season) + 1          # 中間月份
    month = center + 2                          # 最後一個月的下一個月
    y, m = year + (month - 1) // 12, (month - 1) % 12 + 1
    return date(y, m, 1).isoformat()


def season_label(stored: str) -> str:
    """stored_date 的反函數：2026-12-01 → SON 2026。"""
    d = date.fromisoformat(stored)
    center = d.month - 2
    y = d.year
    if center <= 0:
        center += 12
        y -= 1
    return f"{SEASONS[center - 1]} {y}"


def season_text(stored: str) -> str:
    """2026-12-01 → SON 2026（2026/09～2026/11）。"""
    d = date.fromisoformat(stored)
    last_y, last_m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    first_y, first_m = (last_y, last_m - 2) if last_m > 2 else (last_y - 1, last_m + 10)
    return f"{season_label(stored)}（{first_y}/{first_m:02d}～{last_y}/{last_m:02d}）"


def parse(text: str) -> list[tuple[str, float]]:
    out = []
    for line in text.splitlines():
        m = _LINE.match(line)
        if m and m.group(1) in SEASONS:
            out.append((stored_date(m.group(1), int(m.group(2))), float(m.group(4))))
    return out


def collect(ctx: Context) -> int:
    pts = parse(ctx.http.get(URL).text)
    if not pts:
        raise ValueError("NOAA ONI 檔案裡沒有可以解析的資料列（格式可能改了）")
    n = store.upsert_series(ctx.conn, "noaa", "ONI", pts)
    ctx.conn.commit()
    last_d, last_v = max(pts)
    ctx.log(f"  NOAA 聖嬰指數 ONI：{len(pts)} 期，最新 {season_label(last_d)} {last_v:+.2f}")
    return n
