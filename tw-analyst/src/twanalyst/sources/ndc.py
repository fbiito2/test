"""國發會「景氣指標及燈號」（政府資料開放平台資料集 6099，月資料，1982 年起）。

資料集的下載網址會隨每月更新而改變，所以每次先向資料開放平台的 API 查最新的下載網址，再下載 ZIP（約 70 KB）。
ZIP 裡有 5 個 CSV（景氣指標與燈號、領先／同時／落後指標構成項目、景氣對策信號構成項目）；國發會每月會回溯修正歷史。

日期：每筆資料存在「資料月份後第二個月的 1 日」（例如 2026 年 10 月的資料存成 2026-12-01）。
國發會在資料月份的下個月發布（2026-12-01 資料開放平台上已經有 10 月的資料），存在發布之後的日期，
篩選算「同一週一起變動」時才不會用到當時還沒公布的數字。"""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date

from twanalyst import store
from twanalyst.context import Context
from twanalyst.dates import to_float

DATASET_API = "https://data.gov.tw/api/v2/rest/dataset/6099"
MAX_UNZIPPED = 5_000_000   # 解壓後超過這個大小就不讀（正常約 0.2 MB）

# 序列代號 → CSV 欄名（完全相同才算）
COLUMNS = {
    "leading": "領先指標綜合指數",
    "leading_cyc": "領先指標不含趨勢指數",
    "coincident": "同時指標綜合指數",
    "coincident_cyc": "同時指標不含趨勢指數",
    "lagging": "落後指標綜合指數",
    "score": "景氣對策信號綜合分數",
    "export_orders": "外銷訂單動向指數(以家數計)",
}
LABELS = {
    "leading": "領先指標綜合指數", "leading_cyc": "領先指標不含趨勢指數",
    "coincident": "同時指標綜合指數", "coincident_cyc": "同時指標不含趨勢指數",
    "lagging": "落後指標綜合指數", "score": "景氣對策信號綜合分數", "export_orders": "外銷訂單動向指數",
}


def stored_date(ym: str) -> str:
    """YYYYMM（資料月份）→ 存進資料庫的日期：資料月份後第二個月的 1 日。"""
    y, m = int(ym[:4]), int(ym[4:6])
    m += 2
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return date(y, m, 1).isoformat()


def data_month(stored: str) -> str:
    """stored_date 的反函數：2026-12-01 → 2026-10。"""
    d = date.fromisoformat(stored)
    y, m = d.year, d.month - 2
    if m <= 0:
        y, m = y - 1, m + 12
    return f"{y:04d}-{m:02d}"


def download_url(meta: dict) -> str:
    for dist in (meta.get("result") or {}).get("distribution") or []:
        if str(dist.get("resourceFormat", "")).upper() == "ZIP" and dist.get("resourceDownloadUrl"):
            return dist["resourceDownloadUrl"]
    raise ValueError("資料開放平台的資料集 6099 沒有 ZIP 下載網址")


def parse_zip(raw: bytes) -> dict[str, list[tuple[str, float]]]:
    """回傳 序列代號 → [(存檔日期, 值)]。欄位用欄名找（不靠檔名），找不到的序列不回傳。"""
    out: dict[str, list[tuple[str, float]]] = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
            raise ValueError("ZIP 解壓後太大，不讀")
        for info in z.infolist():
            if not info.filename.lower().endswith(".csv") or info.filename.startswith(("schema-", "manifest")):
                continue
            text = z.read(info).decode("utf-8-sig", errors="replace")
            rows = list(csv.reader(io.StringIO(text)))
            if not rows or not rows[0] or rows[0][0].strip() != "Date":
                continue
            header = [h.strip() for h in rows[0]]
            for sid, col in COLUMNS.items():
                if sid in out or col not in header:
                    continue
                i = header.index(col)
                pts = []
                for r in rows[1:]:
                    ym = r[0].strip() if r else ""
                    if len(ym) != 6 or not ym.isdigit() or i >= len(r):
                        continue
                    v = to_float(r[i])
                    if v is not None:
                        pts.append((stored_date(ym), v))
                if pts:
                    out[sid] = pts
    return out


def collect(ctx: Context) -> int:
    meta = ctx.http.get(DATASET_API, headers={"Accept": "application/json"}).json()
    series = parse_zip(ctx.http.get(download_url(meta)).content)
    missing = [COLUMNS[s] for s in COLUMNS if s not in series]
    if not series:
        raise ValueError("景氣指標 ZIP 裡找不到任何預期的欄位（國發會可能改了檔案格式）")
    total = 0
    for sid, pts in series.items():
        total += store.upsert_series(ctx.conn, "ndc", sid, pts)
    ctx.conn.commit()
    last = max(series["score"])[0] if "score" in series else max(max(p) for p in series.values())[0]
    ctx.log(f"  國發會景氣指標：{len(series)} 個序列，最新資料月份 {data_month(last)}"
            + (f"；找不到的欄位：{'、'.join(missing)}" if missing else ""))
    return total
