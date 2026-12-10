"""資料累積進度。

沒有 FinMind 時，個股價格只能靠每天收集證交所／櫃買中心 OpenAPI 的當日快照慢慢累積。
這裡算出每檔標的已有多少交易日與週資料、交易日曆上漏了哪些日子，以及離門檻還差多少：
  - 曝險假設的歷史檢驗：每個假設的週數（與報告相同，來自 sensitivity.run）需達 min_weeks_for_sensitivity；
  - 基準率：prices.base_rate 的視窗數需達 MIN_BASE_RATE_WINDOWS。"""

from __future__ import annotations

import unicodedata

from twanalyst.config import Config
from twanalyst.prices import MIN_BASE_RATE_WINDOWS, PriceSeries, base_rate, price_series
from twanalyst.sensitivity import SensitivityResult, run as run_sensitivity
from twanalyst.store import Connection

# 交易日曆：這兩個 OpenAPI 端點每次都回傳「當月每個交易日」，所以漏收一天，同月之後的收集仍會補上那天的日期。
CALENDAR_SERIES = {"twse": ("twse", "TAIEX"), "tpex": ("tpex", "TPEX_INDEX")}


def trading_calendar(conn: Connection, market: str) -> list[str]:
    source, series_id = CALENDAR_SERIES[market]
    rows = conn.execute("SELECT date FROM series_obs WHERE source=? AND series_id=? AND value IS NOT NULL ORDER BY date",
                        (source, series_id)).fetchall()
    return [r[0] for r in rows]


def missing_days(price_dates: list[str], calendar: list[str]) -> list[str]:
    """交易日曆上、介於第一筆與最後一筆收盤價之間，卻沒有收盤價的日子。
    第一筆之前（還沒開始收集）與最後一筆之後（可能當天快照還沒公布）不算。"""
    if not price_dates or not calendar:
        return []
    have = set(price_dates)
    first, last = min(price_dates), max(price_dates)
    return [d for d in calendar if first <= d <= last and d not in have]


def accumulation(conn: Connection, cfg: Config, series: dict[str, PriceSeries] | None = None,
                 sensitivity: list[SensitivityResult] | None = None, targets: list | None = None) -> dict:
    """targets：要列出的標的（預設是固定追蹤清單）。"""
    horizon = int(cfg.s("horizon_weeks", default=4))
    lookback = int(cfg.s("lookback_weeks", default=156))
    min_weeks = int(cfg.s("min_weeks_for_sensitivity", default=52))
    targets = list(cfg.targets if targets is None else targets)
    if series is None:
        series = {t.code: price_series(conn, t.code) for t in targets}
    if sensitivity is None:
        sensitivity = run_sensitivity(conn, cfg, series)
    calendars = {m: trading_calendar(conn, m) for m in sorted({t.market for t in targets})}
    rows = []
    for t in targets:
        ps = series[t.code]
        dates = [d.date().isoformat() for d in ps.daily.index]
        hyps = [r for r in sensitivity if r.code == t.code]
        # latest_week 為 None 代表因子本身沒有任何資料（例如沒有 FinMind 時的外資買賣超）
        with_data = [r for r in hyps if r.latest_week is not None]
        _, windows = base_rate(ps, horizon, lookback)
        rows.append({
            "code": t.code, "name": t.name, "market": t.market,
            "days": len(dates), "first": dates[0] if dates else None, "last": dates[-1] if dates else None,
            "weeks": int(ps.weekly_index().notna().sum()),
            "missing": missing_days(dates, calendars[t.market]),
            "has_calendar": bool(calendars[t.market]),
            "hypotheses": len(hyps),
            "hypotheses_ready": sum(1 for r in hyps if r.n >= min_weeks),
            "sensitivity_weeks": max((r.n for r in with_data), default=0),
            "factors_without_data": sorted({f"{r.factor_label}，來源 {cfg.factors[r.factor].source}"
                                            for r in hyps if r.latest_week is None}),
            "windows": windows,
        })
    return {"min_weeks": min_weeks, "min_windows": MIN_BASE_RATE_WINDOWS, "horizon_weeks": horizon, "targets": rows}


def ratio(n: int, need: int) -> str:
    return f"{n} ✓" if n >= need else f"{n}/{need}"


def _width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in s)


def _pad(s: str, w: int, right: bool) -> str:
    fill = " " * max(0, w - _width(s))
    return fill + s if right else s + fill


def text_table(headers: list[str], rows: list[list[str]], right: set[int]) -> list[str]:
    """終端機用的對齊表格（中文字以兩格寬計算）。"""
    widths = [max(_width(r[i]) for r in [headers] + rows) for i in range(len(headers))]
    return ["  " + "  ".join(_pad(c, widths[i], i in right) for i, c in enumerate(r)) for r in [headers] + rows]


def table_rows(prog: dict) -> list[list[str]]:
    mw, mn = prog["min_weeks"], prog["min_windows"]
    rows = []
    for r in prog["targets"]:
        label = f"{r['code']} {r['name']}"
        if not r["days"]:
            rows.append([label, "0", "—", "0", "—", f"0/{mw}", f"0/{mn}"])
            continue
        rows.append([label, str(r["days"]), f"{r['first']} ~ {r['last']}", str(r["weeks"]),
                     str(len(r["missing"])) if r["has_calendar"] else "?",
                     ratio(r["sensitivity_weeks"], mw), ratio(r["windows"], mn)])
    return rows


HEADERS = ["標的", "收盤天數", "期間", "週資料", "漏收", "歷史檢驗(週)", "基準率(視窗)"]


def weeks_left(prog: dict) -> tuple[int, int]:
    """以進度最慢的標的計，歷史檢驗與基準率各還要幾週（假設之後每週都有收集到資料）。

    週報酬要兩個相鄰的週資料點，所以 k 個週資料點最多 k−1 週；基準率視窗要相隔 horizon 週的兩個點，
    所以最多 k−horizon 個視窗。中間有整週漏收時實際數量更少，因此取兩種算法中較大的剩餘週數。"""
    mw, mn, h = prog["min_weeks"], prog["min_windows"], prog["horizon_weeks"]
    rows = [r for r in prog["targets"] if r["days"]]
    if not rows:
        return mw + 1, mn + h
    return (max(max(0, mw - r["sensitivity_weeks"], mw + 1 - r["weeks"]) for r in rows),
            max(max(0, mn - r["windows"], mn + h - r["weeks"]) for r in rows))


def missing_text(days: list[str], limit: int = 10) -> str:
    return "、".join(days[:limit]) + (f" 等 {len(days)} 天" if len(days) > limit else "")


def notes(prog: dict) -> list[str]:
    """表格下方的說明（status 與報告共用）。"""
    mw, mn = prog["min_weeks"], prog["min_windows"]
    out = []
    gaps = [r for r in prog["targets"] if r["missing"]]
    if gaps:
        out.append("漏收的交易日（交易日曆上有、但沒有收盤價；多半是那天沒有收集到，個股暫停交易也會出現）："
                   + "；".join(f"{r['code']} {missing_text(r['missing'])}" for r in gaps))
    if any(r["days"] and not r["has_calendar"] for r in prog["targets"]):
        out.append("漏收「?」：還沒有交易日曆（加權指數／櫃買指數）資料，無法檢查；執行 collect --only twse,tpex 後就會有。")
    left_w, left_n = weeks_left(prog)
    if left_w or left_n:
        out.append(f"門檻：每個曝險假設需 {mw} 週才會判定檢驗結果，基準率需 {mn} 個 {prog['horizon_weeks']} 週視窗。"
                   f"每多收集一週各加 1；以最慢的標的計，還要約 {left_w} 週與 {left_n} 週（之後每週都要有資料）。")
    no_data = sorted({f for r in prog["targets"] for f in r["factors_without_data"]})
    if no_data:
        codes = [r["code"] for r in prog["targets"] if r["factors_without_data"]]
        out.append(f"沒有任何資料的因子：{'；'.join(no_data)}。在有資料之前，{'、'.join(codes)} 的相關假設都是「資料不足」。")
    return out


def lines(prog: dict) -> list[str]:
    """命令列 status 用的純文字。"""
    return text_table(HEADERS, table_rows(prog), right={1, 3, 4, 5, 6}) + [f"  {n}" for n in notes(prog)]
