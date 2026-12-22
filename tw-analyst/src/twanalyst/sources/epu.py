"""Economic Policy Uncertainty（https://www.policyuncertainty.com/ ，Creative Commons Attribution 4.0）：
政策不確定性指數，以及「股市波動新聞指數」（Equity Market Volatility Tracker：美國報紙談股市波動的文章裡，提到某個類別的比例）。

2026-12-21 起直接向原作者的網站取（之前經 FRED；FRED 的條款不准腳本擷取）。dataset（settings.yaml 的 macro_series）：
  us_daily      美國經濟政策不確定性（日）      All_Daily_Policy_Data.csv 的 daily_policy_index
  infect_daily  傳染病的股市波動新聞指數（日）  All_Infectious_EMV_Data.csv 的 daily_infect_emv_index
  global        全球經濟政策不確定性（月）      Global_Policy_Uncertainty_Data.xlsx，key＝欄名（GEPU_current 或 GEPU_ppp）
  emv           股市波動新聞指數各類別（月）    EMV_Data.xlsx，key＝欄名（例如 Trade Policy EMV Tracker）

月資料的日期記在當月 1 日（實際要到下個月才公布；算因子時用 exposure.yaml 的 lag_days 往後移）。
每個檔案一次收集只下載一次；檔案是全部歷史（2026-12-21：兩個 csv 各約 0.25 MB，兩個 xlsx 是 18 KB 與 0.44 MB）。
出處要寫清楚（作者、論文、網站），見 report.py 的「資料來源與授權」。"""

from __future__ import annotations

import csv
import io
from datetime import date

from twanalyst.context import Context
from twanalyst.sources import xlsx

BASE = "https://www.policyuncertainty.com/media/"
HOST = "www.policyuncertainty.com"
# dataset → （檔名, 日資料的欄名；月資料是 None，欄名由 key 指定）
FILES = {"us_daily": ("All_Daily_Policy_Data.csv", "daily_policy_index"),
         "infect_daily": ("All_Infectious_EMV_Data.csv", "daily_infect_emv_index"),
         "global": ("Global_Policy_Uncertainty_Data.xlsx", None),
         "emv": ("EMV_Data.xlsx", None)}


def parse_daily_csv(text: str, column: str) -> list[tuple[str, float]]:
    """欄位是 day,month,year,<指數>。日期不成立或數值不是數字的列略過；一列都沒有就當成格式變了。"""
    reader = csv.reader(io.StringIO(text))
    header = [h.strip() for h in next(reader, None) or []]
    if header[:3] != ["day", "month", "year"] or column not in header:
        raise ValueError(f"欄名不符：{header!r}（預期 day,month,year,{column}）")
    i = header.index(column)
    rows: dict[str, float] = {}
    for rec in reader:
        if len(rec) <= i:
            continue
        try:
            rows[date(int(rec[2]), int(rec[1]), int(rec[0])).isoformat()] = float(rec[i])
        except ValueError:
            continue
    if not rows:
        raise ValueError("沒有任何資料列")
    return sorted(rows.items())


def parse_monthly(rows: list[list], column: str) -> list[tuple[str, float]]:
    """工作表第一列是欄名（Year、Month、各指數）。檔尾的空白列與出處說明（Year 不是數字）略過；缺值的月份也略過。
    欄名比對時去掉頭尾空白（2026-12-21 的 EMV_Data.xlsx 有一欄的名稱尾巴多一個空白）。"""
    if not rows:
        raise ValueError("工作表是空的")
    header = [h.strip() if isinstance(h, str) else h for h in rows[0]]
    missing = [c for c in ("Year", "Month", column) if c not in header]
    if missing:
        raise ValueError(f"找不到欄 {missing}（有的欄：{[h for h in header if isinstance(h, str)][:8]}…）")
    iy, im, ic = header.index("Year"), header.index("Month"), header.index(column)

    def cell(r: list, i: int):
        return r[i] if i < len(r) else None

    out: dict[str, float] = {}
    for r in rows[1:]:
        y, m, v = cell(r, iy), cell(r, im), cell(r, ic)
        if not (isinstance(y, float) and isinstance(m, float) and isinstance(v, float)):
            continue
        if not (1 <= int(m) <= 12 and 1900 <= int(y) <= 2200):
            continue
        out[f"{int(y):04d}-{int(m):02d}-01"] = v
    if not out:
        raise ValueError("沒有任何資料列")
    return sorted(out.items())


def fetch(ctx: Context, entries: list, start: str) -> tuple[dict[str, list[tuple[str, float]]], list[str]]:
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("macro", "min_interval_seconds", default=2.0)))
    files: dict[str, object] = {}   # 檔名 → 回應，或下載時的錯誤（同一個檔案的其他序列不再重抓）
    out: dict[str, list[tuple[str, float]]] = {}
    errors: list[str] = []
    for ms in entries:
        try:
            if ms.dataset not in FILES:
                raise ValueError(f"dataset 需為 {sorted(FILES)}")
            fname, column = FILES[ms.dataset]
            if fname not in files:
                try:
                    files[fname] = ctx.http.get(BASE + fname)
                except Exception as e:
                    files[fname] = e
            got = files[fname]
            if isinstance(got, Exception):
                raise got
            if column:
                out[ms.id] = parse_daily_csv(got.content.decode("utf-8-sig", errors="replace"), column)
            else:
                if not ms.key:
                    raise ValueError("要用 key 指定欄名")
                out[ms.id] = parse_monthly(xlsx.read_sheet(got.content), ms.key)
        except Exception as e:  # 單一序列失敗不影響其他序列
            errors.append(f"{ms.id}: {e}")
    return out, errors
