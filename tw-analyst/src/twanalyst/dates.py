"""日期格式轉換：證交所民國日期、櫃買西元日期、營收的民國年月、GDELT 時間戳。"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone


def parse_tw_date(value: object) -> date:
    """支援 1151208（民國7碼）、20261201（西元8碼）、2026-12-01、115/12/08、2026/12/08。"""
    s = str(value).strip()
    if re.fullmatch(r"\d{7}", s):
        return date(int(s[:3]) + 1911, int(s[3:5]), int(s[5:7]))
    if re.fullmatch(r"\d{8}", s):
        return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s)
    m = re.fullmatch(r"(\d{2,4})/(\d{1,2})/(\d{1,2})", s)
    if m:
        y = int(m.group(1))
        if len(m.group(1)) <= 3:
            y += 1911
        return date(y, int(m.group(2)), int(m.group(3)))
    raise ValueError(f"無法辨識的日期格式：{value!r}")


def parse_roc_ym(value: object) -> str:
    """營收「資料年月」：11510 → 2026-10；9912 → 2010-12。回傳 YYYY-MM。"""
    s = str(value).strip()
    if not re.fullmatch(r"\d{4,5}", s):
        raise ValueError(f"無法辨識的民國年月：{value!r}")
    year = int(s[:-2]) + 1911
    month = int(s[-2:])
    if not 1 <= month <= 12:
        raise ValueError(f"月份不合理：{value!r}")
    return f"{year:04d}-{month:02d}"


def parse_gdelt_ts(value: str) -> datetime:
    """20260911T000000Z → 2026-09-11 00:00:00+00:00"""
    return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def to_float(value: object) -> float | None:
    """把 OpenAPI 的字串數字轉成 float；空字串、'--'、'N/A' 等回傳 None。去除千分位逗號與空白。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(",", "").replace("　", "")
    if s in {"", "-", "--", "---", "N/A", "NA", "null", "None", "除權息", "除息", "除權"}:
        return None
    if s.startswith("+"):
        s = s[1:]
    try:
        return float(s)
    except ValueError:
        return None
