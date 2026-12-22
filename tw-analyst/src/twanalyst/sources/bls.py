"""美國勞工統計局（U.S. Bureau of Labor Statistics）Public Data API v1，不用金鑰：
https://api.bls.gov/publicAPI/v1/timeseries/data/<序列代號>

限制（https://www.bls.gov/developers/ ）：每天 25 次查詢。不帶參數的 GET 回最近 3 年（2026-12-21 實測 35 筆），
週報只看最新一期、上月與去年同月，3 年夠用。每個序列一次收集送一個請求。

key（settings.yaml 的 macro_series）＝序列代號，例：
  CUSR0000SA0     消費者物價指數（都市消費者、全部項目、季調，1982-84＝100）
  LNS14000000     失業率（季調，%）
  CES0000000001   非農就業人數（季調，千人）

使用條款（https://www.bls.gov/developers/termsOfService.htm ，2026-12-21 讀）要求：寫明
「BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved from BLS.gov.」
並註明取得資料的日期（都寫在週報的「資料來源與授權」，見 report.py）。

沒公布的月份值是 "-"（例如 2025 年 10 月，政府停擺），略過；period 的 M13 是年平均，也略過。日期記在當月 1 日。"""

from __future__ import annotations

import re

from twanalyst.context import Context

URL = "https://api.bls.gov/publicAPI/v1/timeseries/data/{series}"
HOST = "api.bls.gov"
MONTH = re.compile(r"M(0[1-9]|1[0-2])")


def parse_series(payload: dict, series_id: str) -> list[tuple[str, float]]:
    if not isinstance(payload, dict) or payload.get("status") != "REQUEST_SUCCEEDED":
        status = payload.get("status") if isinstance(payload, dict) else None
        message = payload.get("message") if isinstance(payload, dict) else None
        raise ValueError(f"BLS 沒有處理這個請求：status={status} message={message}")
    series = (payload.get("Results") or {}).get("series") or []
    hit = next((s for s in series if s.get("seriesID") == series_id), None)
    if hit is None:
        raise ValueError(f"BLS 的回應裡沒有序列 {series_id}：message={payload.get('message')}")
    out: dict[str, float] = {}
    for d in hit.get("data") or []:
        m = MONTH.fullmatch(str(d.get("period", "")))
        if not m:
            continue
        try:
            out[f"{int(d['year']):04d}-{m.group(1)}-01"] = float(d.get("value"))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(out.items())


def fetch(ctx: Context, entries: list, start: str) -> tuple[dict[str, list[tuple[str, float]]], list[str]]:
    ctx.http.set_min_interval(HOST, 1.0)
    out: dict[str, list[tuple[str, float]]] = {}
    errors: list[str] = []
    for ms in entries:
        try:
            if not ms.key:
                raise ValueError("要用 key 指定序列代號")
            resp = ctx.http.get(URL.format(series=ms.key))
            out[ms.id] = parse_series(resp.json(), ms.key)
        except Exception as e:  # 單一序列失敗不影響其他序列
            errors.append(f"{ms.id}: {e}")
    return out, errors
