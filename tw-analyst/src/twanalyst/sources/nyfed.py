"""紐約聯邦準備銀行 Markets Data API（https://markets.newyorkfed.org/ ）：聯邦資金有效利率（EFFR）。

使用條款（https://www.newyorkfed.org/privacy/termsofuse ，2026-12-20 讀）明寫內容可以用人工或自動化的方式取用，並授權
使用、複製、散布；用到利率資料時要附上它指定的聲明（寫在週報的「資料來源與授權」，見 report.py）。

dataset（settings.yaml 的 macro_series）：effr。每個營業日上午（紐約時間）公布前一個營業日的利率，所以最新一筆通常是
上一個營業日。請求：…/api/rates/unsecured/effr/search.json?startDate=YYYY-MM-DD&endDate=YYYY-MM-DD ，回應的 refRates
由新到舊。"""

from __future__ import annotations

from datetime import date

from twanalyst.context import Context
from twanalyst.sources import resume_from

URL = "https://markets.newyorkfed.org/api/rates/unsecured/{name}/search.json"
RATES = {"effr": "EFFR"}   # dataset → 回應裡的 type


def parse_rates(payload: dict, rate_type: str) -> list[tuple[str, float]]:
    rows = payload.get("refRates") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("紐約聯準銀行的回應格式不符（沒有 refRates）")
    out: dict[str, float] = {}
    for r in rows:
        if not isinstance(r, dict) or r.get("type") != rate_type or r.get("percentRate") is None:
            continue
        try:
            out[date.fromisoformat(str(r.get("effectiveDate"))).isoformat()] = float(r["percentRate"])
        except ValueError:
            continue
    return sorted(out.items())


def fetch(ctx: Context, entries: list, start: str) -> tuple[dict[str, list[tuple[str, float]]], list[str]]:
    out: dict[str, list[tuple[str, float]]] = {}
    errors: list[str] = []
    for ms in entries:
        try:
            name = ms.dataset or "effr"
            if name not in RATES:
                raise ValueError(f"dataset 需為 {sorted(RATES)}")
            begin = resume_from(ctx.conn, ms.source, ms.id, start)
            resp = ctx.http.get(URL.format(name=name), params={"startDate": begin, "endDate": ctx.today.isoformat()})
            out[ms.id] = parse_rates(resp.json(), RATES[name])
        except Exception as e:  # 單一序列失敗不影響其他序列
            errors.append(f"{ms.id}: {e}")
    return out, errors
