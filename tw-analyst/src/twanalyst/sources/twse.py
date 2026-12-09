"""臺灣證券交易所 OpenAPI（https://openapi.twse.com.tw/v1/）。

只使用官方 OpenAPI：證交所網站使用條款禁止以爬蟲等自動化方式下載網站資料，
OpenAPI 屬政府資料開放平臺授權的開放資料（政府資料開放授權條款），使用時須標註出處。
OpenAPI 只提供「最新一天／最新一期」資料，每次收集存一筆，歷史會逐漸累積；完整歷史請用 FinMind。"""

from __future__ import annotations

from twanalyst import store
from twanalyst.context import Context
from twanalyst.dates import parse_roc_ym, parse_tw_date, to_float
from twanalyst.sources import PartialFailure

BASE = "https://openapi.twse.com.tw/v1"
HOST = "openapi.twse.com.tw"


def _d(value) -> str:
    return parse_tw_date(value).isoformat()


def parse_stock_day_all(records: list[dict], codes: set[str]) -> list[dict]:
    rows = []
    for r in records:
        code = str(r.get("Code", "")).strip()
        if code not in codes:
            continue
        close = to_float(r.get("ClosingPrice"))
        if close is None or close <= 0:
            continue  # 當天無成交價
        rows.append({"code": code, "date": _d(r["Date"]), "open": to_float(r.get("OpeningPrice")),
                     "high": to_float(r.get("HighestPrice")), "low": to_float(r.get("LowestPrice")),
                     "close": close, "volume": to_float(r.get("TradeVolume")), "source": "twse_openapi"})
    return rows


def parse_fmtqik(records: list[dict]) -> dict[str, list[tuple[str, float]]]:
    taiex, value = [], []
    for r in records:
        d = _d(r["Date"])
        if (x := to_float(r.get("TAIEX"))) is not None:
            taiex.append((d, x))
        if (x := to_float(r.get("TradeValue"))) is not None:
            value.append((d, x))
    return {"TAIEX": taiex, "TradeValue": value}


def parse_bwibbu(records: list[dict], codes: set[str]) -> list[dict]:
    rows = []
    for r in records:
        code = str(r.get("Code", "")).strip()
        if code in codes and r.get("Date"):
            rows.append({"code": code, "date": _d(r["Date"]), "pe": to_float(r.get("PEratio")),
                         "dividend_yield": to_float(r.get("DividendYield")), "pb": to_float(r.get("PBratio")),
                         "source": "twse_openapi"})
    return rows


def parse_revenue(records: list[dict], market: str) -> list[dict]:
    """上市 t187ap05_L 與上櫃 mopsfin_t187ap05_O 欄位相同。金額保留 OpenAPI 原始數值。"""
    rows = []
    for r in records:
        code = str(r.get("公司代號", "")).strip()
        if not code or not r.get("資料年月"):
            continue
        rows.append({
            "code": code, "ym": parse_roc_ym(r["資料年月"]), "market": market,
            "name": (r.get("公司名稱") or "").strip(), "industry": (r.get("產業別") or "").strip(),
            "revenue": to_float(r.get("營業收入-當月營收")),
            "last_year_revenue": to_float(r.get("營業收入-去年當月營收")),
            "mom": to_float(r.get("營業收入-上月比較增減(%)")),
            "yoy": to_float(r.get("營業收入-去年同月增減(%)")),
            "cum_revenue": to_float(r.get("累計營業收入-當月累計營收")),
            "cum_last_year": to_float(r.get("累計營業收入-去年累計營收")),
            "cum_yoy": to_float(r.get("累計營業收入-前期比較增減(%)")),
            "note": (r.get("備註") or "").strip(),
            "published": _d(r["出表日期"]) if r.get("出表日期") else None,
        })
    return rows


def parse_twt48u(records: list[dict], codes: set[str]) -> list[dict]:
    """除權除息預告表。純現金除息：參考價 = 前一日收盤價 − 現金股利（還原時計算）。
    含除權（配股、現增）的事件無法只靠此表算出參考價，標記為 rights，報告會提示未還原。"""
    rows = []
    for r in records:
        code = str(r.get("Code", "")).strip()
        if code not in codes or not r.get("Date"):
            continue
        kind_txt = (r.get("Exdividend") or "").strip()
        cash = to_float(r.get("CashDividend"))
        stock_ratio = to_float(r.get("StockDividendRatio"))
        sub_ratio = to_float(r.get("SubscriptionRatio"))
        pure_cash = kind_txt == "息" and cash and not stock_ratio and not sub_ratio
        rows.append({"code": code, "date": _d(r["Date"]), "kind": "cash_dividend" if pure_cash else "rights",
                     "source": "twse_twt48u", "cash_amount": cash if pure_cash else None,
                     "note": f"{kind_txt} 現金股利={r.get('CashDividend') or '-'} 配股率={r.get('StockDividendRatio') or '-'} "
                             f"認購率={r.get('SubscriptionRatio') or '-'}"})
    return rows


def collect(ctx: Context) -> int:
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("twse_tpex", "min_interval_seconds", default=1.0)))
    codes = set(ctx.cfg.target_codes("twse"))
    total = 0
    errors = []

    def fetch(path: str) -> list[dict]:
        data = ctx.http.get(f"{BASE}{path}").json()
        if not isinstance(data, list):
            raise ValueError(f"{path} 回傳格式不是陣列")
        return data

    steps = [
        ("/exchangeReport/STOCK_DAY_ALL", lambda d: store.upsert_prices(ctx.conn, parse_stock_day_all(d, codes))),
        ("/exchangeReport/FMTQIK", lambda d: sum(store.upsert_series(ctx.conn, "twse", k, v)
                                                  for k, v in parse_fmtqik(d).items())),
        ("/exchangeReport/BWIBBU_ALL", lambda d: store.upsert_valuation(ctx.conn, parse_bwibbu(d, codes))),
        ("/opendata/t187ap05_L", lambda d: store.upsert_revenue(ctx.conn, parse_revenue(d, "twse"))),
        ("/exchangeReport/TWT48U_ALL", lambda d: store.upsert_events(ctx.conn, parse_twt48u(d, codes))),
    ]
    for path, handler in steps:
        try:
            n = handler(fetch(path))
            total += n
            ctx.log(f"  TWSE {path}: {n} 筆")
        except Exception as e:
            errors.append(f"{path}: {e}")
    ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
