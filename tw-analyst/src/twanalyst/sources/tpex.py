"""證券櫃檯買賣中心 OpenAPI（https://www.tpex.org.tw/openapi/v1/）。

只使用官方 OpenAPI（櫃買中心網站使用條款同樣禁止以爬蟲自動下載網站資料）；使用時須標註出處。
和 twse.py 一樣：追蹤標的存完整欄位，其餘上櫃公司只存篩選要用的欄位。"""

from __future__ import annotations

from twanalyst import store, universe
from twanalyst.context import Context
from twanalyst.dates import parse_tw_date, to_float
from twanalyst.sources import PartialFailure
from twanalyst.sources.twse import parse_disposals, parse_listings, parse_revenue

BASE = "https://www.tpex.org.tw/openapi/v1"
HOST = "www.tpex.org.tw"


def _d(value) -> str:
    return parse_tw_date(value).isoformat()


def clean_label(s: str) -> str:
    return (s or "").replace("　", "").replace("*", "").strip()


def parse_close_quotes(records: list[dict], codes: set[str] | None = None) -> list[dict]:
    """codes=None 表示全部代號都留（這張表大部分是權證，存之前要再篩）。"""
    rows = []
    for r in records:
        code = str(r.get("SecuritiesCompanyCode", "")).strip()
        if not code or (codes is not None and code not in codes):
            continue
        close = to_float(r.get("Close"))
        if close is None or close <= 0:
            continue
        rows.append({"code": code, "date": _d(r["Date"]), "open": to_float(r.get("Open")),
                     "high": to_float(r.get("High")), "low": to_float(r.get("Low")), "close": close,
                     "volume": to_float(r.get("TradingShares")),
                     "ref_next": to_float(r.get("NextReferencePrice")), "source": "tpex_openapi",
                     "name": (r.get("CompanyName") or "").strip(), "value": to_float(r.get("TransactionAmount"))})
    return rows


def parse_index(records: list[dict]) -> list[tuple[str, float]]:
    return [(_d(r["Date"]), x) for r in records if (x := to_float(r.get("Close"))) is not None]


def parse_3insti_summary(records: list[dict]) -> dict[str, list[tuple[str, float]]]:
    out: dict[str, list[tuple[str, float]]] = {}
    for r in records:
        label = clean_label(r.get("Investor", ""))
        net = to_float(r.get("Net"))
        if label and net is not None and r.get("Date"):
            out.setdefault(f"inst:{label}:net", []).append((_d(r["Date"]), net))
    return out


def parse_peratio(records: list[dict], codes: set[str] | None = None) -> list[dict]:
    rows = []
    for r in records:
        code = str(r.get("SecuritiesCompanyCode", "")).strip()
        if code and (codes is None or code in codes) and r.get("Date"):
            rows.append({"code": code, "date": _d(r["Date"]), "pe": to_float(r.get("PriceEarningRatio")),
                         "dividend_yield": to_float(r.get("YieldRatio")), "pb": to_float(r.get("PriceBookRatio")),
                         "source": "tpex_openapi"})
    return rows


def parse_exright_daily(records: list[dict], codes: set[str] | None = None) -> list[dict]:
    """除權除息計算結果表：直接提供除權息參考價。"""
    rows = []
    for r in records:
        code = str(r.get("SecuritiesCompanyCode", "")).strip()
        if not code or (codes is not None and code not in codes) or not r.get("Date"):
            continue
        rows.append({"code": code, "date": _d(r["Date"]), "kind": "exright", "source": "tpex_exright",
                     "before_price": to_float(r.get("ClosePriceBeforeExRightsDiviend")),
                     "ref_price": to_float(r.get("ExRightsDiviendQuote")),
                     "cash_amount": to_float(r.get("CashDividend")),
                     "note": (r.get("ExRightsDiviend") or "").strip()})
    return rows


def collect(ctx: Context) -> int:
    ctx.http.set_min_interval(HOST, float(ctx.cfg.s("twse_tpex", "min_interval_seconds", default=1.0)))
    conn, cfg = ctx.conn, ctx.cfg
    total = 0
    errors = []

    def fetch(path: str) -> list[dict]:
        data = ctx.http.get(f"{BASE}{path}").json()
        if not isinstance(data, list):
            raise ValueError(f"{path} 回傳格式不是陣列")
        return data

    steps = [
        # 月營收排第一：它的公司名單決定哪些代號算「上櫃公司」（行情表大部分是權證，只留公司與追蹤標的）
        ("/mopsfin_t187ap05_O", lambda d: store.upsert_revenue(conn, parse_revenue(d, "tpex"))),
        ("/tpex_mainboard_daily_close_quotes", lambda d: universe.store_quotes(conn, cfg, parse_close_quotes(d), "tpex")),
        ("/tpex_index", lambda d: store.upsert_series(conn, "tpex", "TPEX_INDEX", parse_index(d))),
        ("/tpex_3insti_summary", lambda d: sum(store.upsert_series(conn, "tpex", k, v)
                                               for k, v in parse_3insti_summary(d).items())),
        ("/tpex_mainboard_peratio_analysis", lambda d: universe.store_valuation(conn, cfg, parse_peratio(d), "tpex_openapi")),
        ("/tpex_exright_daily", lambda d: store.upsert_events(conn, parse_exright_daily(d))),
        ("/tpex_disposal_information", lambda d: store.upsert_disposals(conn, parse_disposals(d, "tpex"))),
        ("/mopsfin_t187ap03_O", lambda d: store.upsert_listings(conn, parse_listings(d, "tpex"))),
    ]
    for path, handler in steps:
        try:
            n = handler(fetch(path))
            total += n
            ctx.log(f"  TPEx {path}: {n} 筆")
        except Exception as e:
            errors.append(f"{path}: {e}")
    ctx.conn.commit()
    if errors:
        raise PartialFailure(total, errors)
    return total
