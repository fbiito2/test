"""FinMind（https://finmindtrade.com/）：台股歷史股價、除權息／分割／面額變更／減資參考價、大盤法人與融資。

需要使用者自己的 token（環境變數 FINMIND_TOKEN）。注意事項（依 FinMind 文件）：
- 短時間大量 4xx 錯誤會被封鎖 IP，所以 4xx 一律不重試；402 代表額度用完，本次收集立即停止。
- 週日 00:00–03:00 維護。
- 使用條款：僅供研究參考，不可公開即時顯示、轉散布原始資料或做鏡像服務 → 資料只存在本機資料庫。"""

from __future__ import annotations

import os
from datetime import date, timedelta

from twanalyst import store
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.sources import PartialFailure

URL = "https://api.finmindtrade.com/api/v4/data"
HOST = "api.finmindtrade.com"


class QuotaExceeded(RuntimeError):
    pass


def check_payload(payload: dict, dataset: str) -> list[dict]:
    if not isinstance(payload, dict) or "data" not in payload:
        raise ValueError(f"FinMind {dataset} 回應格式不符")
    status = payload.get("status")
    if status not in (200, None) or str(payload.get("msg", "success")).lower() != "success":
        raise ValueError(f"FinMind {dataset}：status={status} msg={payload.get('msg')}")
    return payload["data"] or []


def parse_prices(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        close = r.get("close")
        if close is None or float(close) <= 0:  # 0 代表當天沒有公布成交價
            continue
        out.append({"code": str(r["stock_id"]), "date": r["date"], "open": r.get("open"), "high": r.get("max"),
                    "low": r.get("min"), "close": float(close), "volume": r.get("Trading_Volume"),
                    "source": "finmind"})
    return out


def parse_dividend_result(rows: list[dict]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "dividend", "source": "finmind",
             "before_price": r.get("before_price"), "ref_price": r.get("after_price"),
             "note": f"{r.get('stock_or_cache_dividend', '')} {r.get('stock_and_cache_dividend', '')}".strip()}
            for r in rows if r.get("after_price")]


def parse_split(rows: list[dict], codes: set[str]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "split", "source": "finmind",
             "before_price": r.get("before_price"), "ref_price": r.get("after_price"), "note": r.get("type")}
            for r in rows if str(r.get("stock_id")) in codes and r.get("after_price")]


def parse_par_value(rows: list[dict], codes: set[str]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "par_value", "source": "finmind",
             "before_price": r.get("before_close"), "ref_price": r.get("after_ref_close"), "note": "面額變更"}
            for r in rows if str(r.get("stock_id")) in codes and r.get("after_ref_close")]


def parse_capital_reduction(rows: list[dict]) -> list[dict]:
    return [{"code": str(r["stock_id"]), "date": r["date"], "kind": "capital_reduction", "source": "finmind",
             "before_price": r.get("ClosingPriceonTheLastTradingDay"),
             "ref_price": r.get("PostReductionReferencePrice"), "note": r.get("ReasonforCapitalReduction")}
            for r in rows if r.get("PostReductionReferencePrice")]


def parse_total_institutional(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in rows:
        if r.get("buy") is None or r.get("sell") is None:
            continue
        out.setdefault(f"inst:{r['name']}:net", []).append((r["date"], float(r["buy"]) - float(r["sell"])))
    return out


def parse_total_margin(rows: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in rows:
        if r.get("TodayBalance") is None:
            continue
        out.setdefault(f"margin:{r['name']}:TodayBalance", []).append((r["date"], float(r["TodayBalance"])))
    return out


def parse_total_return_index(rows: list[dict], index_id: str) -> list[tuple[str, float]]:
    return [(r["date"], float(r["price"])) for r in rows if r.get("price") is not None]


def _next_start(last: str | None, default: str) -> str:
    if not last:
        return default
    return (date.fromisoformat(last) + timedelta(days=1)).isoformat()


def collect(ctx: Context) -> int:
    token_env = ctx.cfg.s("finmind", "token_env", default="FINMIND_TOKEN")
    token = os.environ.get(token_env, "").strip()
    if not token:
        raise RuntimeError(f"未設定 {token_env}，略過 FinMind（無法取得完整歷史股價與法人資料）")
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("finmind", "min_interval_seconds", default=1.0)))
    headers = {"Authorization": f"Bearer {token}"}
    backfill = str(ctx.cfg.s("finmind", "backfill_start", default="2019-01-01"))
    today = ctx.today.isoformat()
    codes = ctx.cfg.target_codes()
    total = 0
    errors: list[str] = []

    def get(dataset: str, **params) -> list[dict]:
        try:
            resp = ctx.http.get(URL, params={"dataset": dataset, **params}, headers=headers,
                                retry_statuses=(502, 503, 504))
        except HttpError as e:
            if e.status == 402:
                raise QuotaExceeded(f"FinMind 額度已用完（402）：{e.message}") from e
            raise
        return check_payload(resp.json(), dataset)

    def step(label: str, fn) -> None:
        nonlocal total
        try:
            n = fn()
            total += n
            ctx.log(f"  FinMind {label}: {n} 筆")
        except QuotaExceeded:
            raise
        except Exception as e:
            errors.append(f"{label}: {e}")

    try:
        for code in codes:
            last = store.max_date(ctx.conn, "prices", "code=? AND source='finmind'", (code,))
            start = _next_start(last, backfill)
            if start <= today:
                step(f"{code} 股價", lambda: store.upsert_prices(
                    ctx.conn, parse_prices(get("TaiwanStockPrice", data_id=code, start_date=start, end_date=today))))
            step(f"{code} 除權息", lambda: store.upsert_events(
                ctx.conn, parse_dividend_result(get("TaiwanStockDividendResult", data_id=code, start_date=backfill))))
            step(f"{code} 減資", lambda: store.upsert_events(ctx.conn, parse_capital_reduction(
                get("TaiwanStockCapitalReductionReferencePrice", data_id=code, start_date=backfill))))
            ctx.conn.commit()

        cs = set(codes)
        step("分割", lambda: store.upsert_events(ctx.conn, parse_split(get("TaiwanStockSplitPrice"), cs)))
        step("面額變更", lambda: store.upsert_events(
            ctx.conn, parse_par_value(get("TaiwanStockParValueChange", start_date=max(backfill, "2020-01-01")), cs)))

        for idx in ("TAIEX", "TPEx"):
            last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id=?", (f"TRI:{idx}",))
            start = _next_start(last, backfill)
            if start <= today:
                step(f"報酬指數 {idx}", lambda: store.upsert_series(ctx.conn, "finmind", f"TRI:{idx}", parse_total_return_index(
                    get("TaiwanStockTotalReturnIndex", data_id=idx, start_date=start, end_date=today), idx)))

        last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id LIKE 'inst:%'")
        start = _next_start(last, backfill)
        if start <= today:
            step("大盤法人", lambda: sum(store.upsert_series(ctx.conn, "finmind", k, v) for k, v in parse_total_institutional(
                get("TaiwanStockTotalInstitutionalInvestors", start_date=start, end_date=today)).items()))

        last = store.max_date(ctx.conn, "series_obs", "source='finmind' AND series_id LIKE 'margin:%'")
        start = _next_start(last, backfill)
        if start <= today:
            step("大盤融資券", lambda: sum(store.upsert_series(ctx.conn, "finmind", k, v) for k, v in parse_total_margin(
                get("TaiwanStockTotalMarginPurchaseShortSale", start_date=start, end_date=today)).items()))
    except QuotaExceeded as e:
        errors.append(str(e))
    finally:
        ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
