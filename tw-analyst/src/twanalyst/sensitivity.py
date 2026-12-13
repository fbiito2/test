"""用歷史週資料檢驗曝險假設：標的週報酬對因子週變化做單變數迴歸（同週、非預測）。

結果只說明「過去同一週內，兩者一起動的方向與強度」，不代表因子可以預測下一週。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from twanalyst.config import Config, Factor, Hypothesis

TAIPEI = timezone(timedelta(hours=8), "Asia/Taipei")  # 和 context.TAIPEI 相同（context 會引入 http，這裡不引入）
from twanalyst.prices import PriceSeries
from twanalyst.signals import load_series
from twanalyst.store import Connection


@dataclass
class SensitivityResult:
    code: str
    factor: str
    factor_label: str
    sign: int
    mechanism: str
    n: int
    beta: float | None
    t: float | None
    corr: float | None
    verdict: str
    latest_factor_change: float | None
    latest_week: str | None
    # 因子單位差很多（外資買賣超是億元、VIX 是點），β 的大小不能互相比較；
    # effect_1sd = β × 因子週變化的標準差 = 因子變動一個標準差時，同週報酬平均差多少，可以跨因子比較。
    x_sd: float | None = None
    effect_1sd: float | None = None
    # latest_week 那一週裡最後一筆原始資料的日期；早於 latest_week（週五）代表這週還沒過完，
    # 例如週加總的外資買賣超只加了週一到週三，不能直接拿來跟整週的標準差比。
    latest_obs: str | None = None


def factor_weekly(conn: Connection, f: Factor, end: date | None = None) -> pd.Series:
    return factor_data(conn, f, end)[0]


def factor_data(conn: Connection, f: Factor, end: date | None = None) -> tuple[pd.Series, str | None]:
    """回傳（因子週序列, 最後一週裡最後一筆原始資料的日期）。
    end：月資料（ffill）沿用上一筆一直延伸到 end 當天或之前的最後一個週五；沒給就用今天（台北時間）。"""
    s = load_series(conn, f.source, f.series)
    if f.lag_days and not s.empty:
        # 月指數記在當月 1 日、下個月初才公布：日期往後移，數字才落在「實際知道它」的那一週（見 config.Factor.lag_days）
        s = s.copy()
        s.index = s.index + pd.Timedelta(days=f.lag_days)
        cutoff = pd.Timestamp(end or datetime.now(TAIPEI).date())
        s = s[s.index <= cutoff]   # 往後移之後落在未來的（還沒公布）不算
    x = _weekly(s, f, end)
    if x.empty:
        return x, None
    # W-FRI 的標籤是該週週五、區間包含週五，所以「≤ 最後一週的標籤」的最後一筆就是那週最後一筆
    return x, s.index[s.index <= x.index[-1]].max().date().isoformat()


def _weekly(s: pd.Series, f: Factor, end: date | None = None) -> pd.Series:
    if s.empty:
        return s
    if f.scale != 1:
        s = s * f.scale
    r = s.resample("W-FRI")
    w = r.last() if f.agg == "last" else r.mean() if f.agg == "mean" else r.sum(min_count=1)
    if f.ffill:
        # 月資料：沒有新資料的週沿用上一筆（週變化是 0），延伸到最近一週；不延伸的話，和其他因子對齊（dropna）時
        # 會把所有因子的最近幾週一起丟掉
        stop = pd.Timestamp(end or datetime.now(TAIPEI).date())
        stop = stop - pd.Timedelta(days=(stop.weekday() - 4) % 7)
        if stop > w.index[-1]:
            w = w.reindex(pd.date_range(w.index[0], stop, freq="W-FRI"))
        w = w.ffill()
    if f.transform == "diff":
        x = w.diff()
    elif f.transform == "pct":
        x = w / w.shift(1) - 1
    else:
        x = w
    return x.replace([np.inf, -np.inf], np.nan).dropna()


def ols(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float] | None:
    """回傳 (beta, t, corr)；樣本不足或 x 沒有變異時回傳 None。"""
    n = len(x)
    if n < 3:
        return None
    xm, ym = x.mean(), y.mean()
    sxx = float(((x - xm) ** 2).sum())
    syy = float(((y - ym) ** 2).sum())
    if sxx == 0 or syy == 0:
        return None
    beta = float(((x - xm) * (y - ym)).sum() / sxx)
    alpha = ym - beta * xm
    resid = y - alpha - beta * x
    s2 = float((resid ** 2).sum()) / (n - 2)
    se = math.sqrt(s2 / sxx) if s2 > 0 else 0.0
    t = beta / se if se > 0 else math.copysign(math.inf, beta)
    corr = float(((x - xm) * (y - ym)).sum() / math.sqrt(sxx * syy))
    return beta, float(t), corr


def verdict(sign: int, beta: float | None, t: float | None, n: int, min_n: int) -> str:
    if n < min_n or beta is None or t is None:
        return "資料不足"
    significant = abs(t) >= 2
    if sign == 0:
        return ("資料顯示正向" if beta > 0 else "資料顯示負向") + ("（顯著）" if significant else "（不顯著）")
    if sign * beta > 0:
        return "支持" if significant else "方向一致但不顯著"
    return "與假設相反" if significant else "相反但不顯著"


def run(conn: Connection, cfg: Config, series: dict[str, PriceSeries]) -> list[SensitivityResult]:
    lookback = int(cfg.s("lookback_weeks", default=156))
    min_n = int(cfg.s("min_weeks_for_sensitivity", default=52))
    cache: dict[str, tuple[pd.Series, str | None]] = {}
    out: list[SensitivityResult] = []
    for h in cfg.hypotheses:
        f = cfg.factors[h.factor]
        if f.key not in cache:
            cache[f.key] = factor_data(conn, f)
        x_all, latest_obs = cache[f.key]
        ps = series.get(h.code)
        y_all = ps.weekly_returns() if ps is not None else pd.Series(dtype=float)
        latest = float(x_all.iloc[-1]) if not x_all.empty else None
        latest_week = x_all.index[-1].date().isoformat() if not x_all.empty else None
        df = pd.concat({"x": x_all, "y": y_all}, axis=1).dropna().iloc[-lookback:]
        res = ols(df["x"].to_numpy(), df["y"].to_numpy()) if len(df) >= 3 else None
        beta, t, corr = res if res else (None, None, None)
        x_sd = float(df["x"].std(ddof=1)) if res else None
        out.append(SensitivityResult(code=h.code, factor=f.key, factor_label=f.label, sign=h.sign,
                                     mechanism=h.mechanism, n=len(df), beta=beta, t=t, corr=corr,
                                     verdict=verdict(h.sign, beta, t, len(df), min_n),
                                     latest_factor_change=latest, latest_week=latest_week,
                                     x_sd=x_sd, effect_1sd=beta * x_sd if res else None,
                                     latest_obs=latest_obs))
    return out


def hypothesis_for(cfg: Config, code: str) -> list[Hypothesis]:
    return [h for h in cfg.hypotheses if h.code == code]
