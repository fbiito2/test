"""還原（除權息、分割、面額變更、減資）後的日報酬、週資料與基準率。

日報酬 r_t = close_t / ref_t − 1：
  - 一般交易日 ref_t = 前一個交易日收盤價；
  - 事件日 ref_t = 事件參考價（FinMind 的 after_price / after_ref_close / 減資後參考價，
    或櫃買 OpenAPI 的除權息參考價；證交所純現金除息則用 前一日收盤 − 現金股利）；
  - 只有 OpenAPI 快照時，櫃買前一日的「次日參考價」若不等於收盤價，也視為參考價。
非事件日 |r| > 50% 視為資料問題：該日報酬設為缺值並提出警示。"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from twanalyst.store import Connection, read_df

EVENT_PRIORITY = {"finmind": 0, "tpex_exright": 1, "twse_twt48u": 2}
MIN_BASE_RATE_WINDOWS = 52  # 基準率至少要這麼多個（重疊的）視窗才計算


@dataclass
class PriceSeries:
    code: str
    daily: pd.DataFrame              # index=日期(Timestamp)；欄位 close, ret, index, source
    warnings: list[str] = field(default_factory=list)
    unadjusted_note: str | None = None  # 只有快照資料時的說明

    @property
    def empty(self) -> bool:
        return self.daily.empty

    @property
    def last_date(self) -> date | None:
        return None if self.daily.empty else self.daily.index[-1].date()

    @property
    def last_close(self) -> float | None:
        return None if self.daily.empty else float(self.daily["close"].iloc[-1])

    def index_at(self, d: date, tolerance_days: int = 5) -> float | None:
        """d 當天或之前最近一個交易日的還原指數；若最近交易日離 d 超過 tolerance_days 則回傳 None。"""
        if self.daily.empty:
            return None
        ts = pd.Timestamp(d)
        sub = self.daily.loc[:ts]
        if sub.empty:
            return None
        if (ts - sub.index[-1]).days > tolerance_days:
            return None
        return float(sub["index"].iloc[-1])

    def ret_between(self, start: date, end: date, tolerance_days: int = 5) -> float | None:
        a, b = self.index_at(start, tolerance_days), self.index_at(end, tolerance_days)
        if a is None or b is None or a == 0:
            return None
        return b / a - 1

    def trailing_return(self, days: int) -> float | None:
        if self.daily.empty:
            return None
        last = self.last_date
        return self.ret_between(last - timedelta(days=days), last)

    def weekly_index(self) -> pd.Series:
        """每週五（W-FRI）最後一個還原指數；沒有資料的週為缺值（不會讓報酬跨週）。"""
        if self.daily.empty:
            return pd.Series(dtype=float)
        return self.daily["index"].resample("W-FRI").last()

    def weekly_returns(self) -> pd.Series:
        w = self.weekly_index()
        return (w / w.shift(1) - 1).dropna()


def merge_prices(full: pd.DataFrame, compact: pd.DataFrame) -> pd.DataFrame:
    """prices 表（追蹤標的，完整欄位）和 universe_prices 表（全市場篩選用，只有收盤價）合成一條日線。
    兩張表存的都是未還原收盤價；同一天兩邊都有時用 prices 表的。欄位：date（字串）、close、ref_next、source。"""
    if compact.empty:
        return full
    compact = compact[~compact["date"].isin(set(full["date"]))].assign(ref_next=math.nan, source="universe")
    if full.empty:
        return compact[["date", "close", "ref_next", "source"]].reset_index(drop=True)
    return (pd.concat([full, compact[["date", "close", "ref_next", "source"]]], ignore_index=True)
            .sort_values("date", kind="stable").reset_index(drop=True))


def indexed(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    df = df.copy()
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")


def load_prices(conn: Connection, code: str) -> pd.DataFrame:
    full = read_df(conn, "SELECT date, close, ref_next, source FROM prices WHERE code=? AND close>0 ORDER BY date", (code,))
    compact = read_df(conn, "SELECT date, close FROM universe_prices WHERE code=? AND close>0 ORDER BY date", (code,))
    return indexed(merge_prices(full, compact))


def load_events(conn: Connection, code: str) -> list[dict]:
    rows = conn.execute("SELECT * FROM price_events WHERE code=? ORDER BY date, kind, source", (code,)).fetchall()
    return [dict(r) for r in rows]


def _usable(ev: dict) -> bool:
    if ev.get("ref_price"):
        return True
    return ev.get("kind") == "cash_dividend" and bool(ev.get("cash_amount"))


def compute_series(code: str, prices: pd.DataFrame, events: list[dict], max_abs_return: float = 0.5) -> PriceSeries:
    if prices.empty:
        return PriceSeries(code=code, daily=pd.DataFrame(columns=["close", "ret", "index", "source"]))
    warnings: list[str] = []
    dates = list(prices.index)
    closes = prices["close"].astype(float).tolist()
    ref_next = prices["ref_next"].tolist() if "ref_next" in prices else [None] * len(dates)
    sources = prices["source"].tolist()

    # 事件對應到「事件日當天或之後的第一個交易日」（停止買賣期間的事件會落在恢復買賣日）
    by_day: dict[pd.Timestamp, dict] = {}
    unusable: dict[pd.Timestamp, dict] = {}
    for ev in events:
        ts = pd.Timestamp(ev["date"])
        i = bisect.bisect_left(dates, ts)
        if i == 0 or i >= len(dates):
            continue  # 早於第一筆或晚於最後一筆價格：無法使用
        day = dates[i]
        if (day - ts).days > 31:
            continue
        if not _usable(ev):
            unusable.setdefault(day, ev)
            continue
        cur = by_day.get(day)
        if cur is None or EVENT_PRIORITY.get(ev["source"], 9) < EVENT_PRIORITY.get(cur["source"], 9):
            by_day[day] = ev

    rets = [math.nan]
    for i in range(1, len(dates)):
        prev_close, c, day = closes[i - 1], closes[i], dates[i]
        ev = by_day.get(day)
        if ev is not None:
            ref = ev["ref_price"] if ev.get("ref_price") else prev_close - float(ev["cash_amount"])
        else:
            ref = prev_close
            rn = ref_next[i - 1]
            if (sources[i - 1] == "tpex_openapi" and rn is not None and not pd.isna(rn) and rn > 0
                    and abs(rn - prev_close) > 1e-9):
                ref = float(rn)
            if day in unusable:
                warnings.append(f"{code} {day.date()} 有除權事件（{unusable[day].get('note') or unusable[day]['kind']}），"
                                "缺少參考價，當日報酬未還原")
        r = c / ref - 1 if ref and ref > 0 else math.nan
        if not math.isnan(r) and abs(r) > max_abs_return:
            warnings.append(f"{code} {day.date()} 單日報酬 {r:+.1%} 超過 ±{max_abs_return:.0%}，"
                            "疑似缺少除權息/分割資料，該日報酬以缺值處理")
            r = math.nan
        rets.append(r)

    daily = pd.DataFrame({"close": closes, "ret": rets, "source": sources}, index=pd.DatetimeIndex(dates))
    daily["index"] = (1 + daily["ret"].fillna(0.0)).cumprod()
    note = None
    if (daily["source"] != "finmind").all():
        has_events = bool(by_day)
        if (daily["source"] == "universe").any():
            # 全市場篩選用的歷史收盤價（FinMind 逐檔補的未還原價）＋每日快照
            note = ("股價是全市場篩選用的未還原收盤價："
                    + ("已用查得到的除權息、分割資料還原。" if has_events else "期間內沒有查到除權息資料（可能沒有配息，也可能還沒查）。"))
        else:
            note = ("只有證交所／櫃買 OpenAPI 每日快照（沒有 FinMind 的歷史股價）："
                    + ("已用除權息預告／計算結果表與次日參考價還原。" if has_events else "期間內沒有可用的除權息資料。")
                    + "快照有缺漏時，相鄰兩筆之間的報酬會跨越多天。")
    return PriceSeries(code=code, daily=daily, warnings=warnings, unadjusted_note=note)


def price_series(conn: Connection, code: str) -> PriceSeries:
    return compute_series(code, load_prices(conn, code), load_events(conn, code))


def base_rate(ps: PriceSeries, horizon_weeks: int, lookback_weeks: int,
              min_windows: int = MIN_BASE_RATE_WINDOWS) -> tuple[float | None, int]:
    """最近最多 lookback_weeks 週中，任一週五起算 horizon_weeks 週後還原報酬 > 0 的比例（重疊視窗）。
    回傳 (比例, 視窗數)；視窗數不足 min_windows 時比例為 None。"""
    w = ps.weekly_index()
    if w.dropna().empty:
        return None, 0
    w = w.iloc[-(lookback_weeks + horizon_weeks + 1):]
    fwd = (w.shift(-horizon_weeks) / w - 1).dropna()
    n = len(fwd)
    if n < min_windows:
        return None, n
    return float((fwd > 0).mean()), n
