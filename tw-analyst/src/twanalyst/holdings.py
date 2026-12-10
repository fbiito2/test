"""持股：市值、未實現損益，以及程式算出來的參考價位。

參考價位全部由歷史收盤價算出，AI 只能從裡面選（用代號），不能自己提出價位數字。
損益只算價差：現價 × 股數 − 成本 × 股數，沒有算手續費、證交稅，也沒有算持有期間領到的股利。
買進成本是選填的：沒填的持股照樣有市值、占比與參考價位，只是沒有損益，也沒有「你的成本」這個價位。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from twanalyst.config import Holding
from twanalyst.prices import MIN_BASE_RATE_WINDOWS, PriceSeries

# 價位代號 → 說明（順序就是報告裡列出的順序）
LEVELS = {
    "ma20": "20 日均線",
    "ma60": "60 日均線",
    "low_12w": "近 12 週最低收盤",
    "high_12w": "近 12 週最高收盤",
    "low_52w": "近 52 週最低收盤",
    "high_52w": "近 52 週最高收盤",
    "range_low": "未來 4 週常見區間下緣",
    "range_high": "未來 4 週常見區間上緣",
    "cost": "你的成本",
}
NONE = "none"                     # AI 認為沒有合適的價位時選這個
ACTIONS = ("加碼", "續抱", "減碼", "出場")
WINDOW_TOLERANCE_DAYS = 7         # 「近 12 週／52 週」的資料起點最多可以晚幾天


def adjusted_closes(ps: PriceSeries) -> pd.Series:
    """以最後一天收盤價為準、往回還原除權息後的收盤價，可以直接和現價比。期間內沒有除權息時就等於原始收盤價。"""
    d = ps.daily
    return d["index"] / float(d["index"].iloc[-1]) * float(d["close"].iloc[-1])


def levels(ps: PriceSeries, cost: float | None = None, horizon_weeks: int = 4, lookback_weeks: int = 156) -> dict[str, float]:
    """算得出來的價位才會出現在結果裡（歷史不夠長的就沒有）。"""
    if ps.empty:
        return {"cost": round(float(cost), 2)} if cost else {}
    s = adjusted_closes(ps)
    last_ts, last = s.index[-1], float(s.iloc[-1])
    out: dict[str, float] = {}
    if len(s) >= 20:
        out["ma20"] = float(s.iloc[-20:].mean())
    if len(s) >= 60:
        out["ma60"] = float(s.iloc[-60:].mean())
    for key, days in (("12w", 84), ("52w", 364)):
        start = last_ts - pd.Timedelta(days=days)
        if s.index[0] <= start + pd.Timedelta(days=WINDOW_TOLERANCE_DAYS):
            w = s.loc[start:]
            out[f"low_{key}"], out[f"high_{key}"] = float(w.min()), float(w.max())
    w = ps.weekly_index().iloc[-(lookback_weeks + horizon_weeks + 1):]
    fwd = (w.shift(-horizon_weeks) / w - 1).dropna()
    if len(fwd) >= MIN_BASE_RATE_WINDOWS:
        # 過去每週起算的 4 週報酬，中間 80% 落在這個範圍；換算成以現價為準的價位
        out["range_low"] = last * (1 + float(fwd.quantile(0.1)))
        out["range_high"] = last * (1 + float(fwd.quantile(0.9)))
    if cost:
        out["cost"] = float(cost)
    return {k: round(out[k], 2) for k in LEVELS if k in out}


def position(h: Holding, ps: PriceSeries) -> dict:
    """一檔持股的市值與損益。沒有填成本的：cost、cost_value、pnl、pnl_pct 都是 None。"""
    row = {"code": h.code, "shares": h.shares, "cost": h.cost, "bought": h.bought,
           "cost_value": h.shares * h.cost if h.cost else None,
           "last_close": None, "last_date": None, "value": None, "pnl": None, "pnl_pct": None, "weight": None}
    if not ps.empty:
        last = float(ps.last_close)
        row.update({"last_close": last, "last_date": ps.last_date.isoformat(), "value": h.shares * last})
        if h.cost:
            row.update({"pnl": h.shares * (last - h.cost), "pnl_pct": last / h.cost - 1})
    return row


def positions(holdings: list[Holding], series: dict[str, PriceSeries]) -> tuple[list[dict], dict]:
    """回傳（每檔一列, 合計）。weight：占全部持股市值的比例（只算有現價的）。

    合計的成本與損益只算「有現價、也有填成本」的那幾檔（n_costed 檔，市值 costed_value）；
    其餘的只計入市值合計 value。"""
    rows = [position(h, series[h.code]) for h in holdings]
    total_value = sum(r["value"] for r in rows if r["value"] is not None)
    for r in rows:
        if r["value"] is not None and total_value > 0:
            r["weight"] = r["value"] / total_value
    priced = [r for r in rows if r["value"] is not None]
    costed = [r for r in priced if r["cost_value"] is not None]
    costed_value = sum(r["value"] for r in costed)
    cost_value = sum(r["cost_value"] for r in costed)
    total = {"n": len(rows), "n_priced": len(priced), "n_costed": len(costed), "value": total_value,
             "costed_value": costed_value, "cost_value": cost_value, "pnl": costed_value - cost_value,
             "pnl_pct": (costed_value / cost_value - 1) if cost_value > 0 else None}
    return rows, total


def costed_count(total: dict) -> int:
    """合計裡有幾檔算了損益。舊的事實包沒有這一欄：那時成本是必填的，有現價的每一檔都算。"""
    return total.get("n_costed", total.get("n_priced", 0))


def total_text(total: dict) -> str:
    """合計那一句裡的市值、成本與損益；沒填成本的持股不算進成本與損益，並寫明算了幾檔。"""
    text = f"市值合計 {total['value']:,.0f} 元"
    n = costed_count(total)
    others = total["n_priced"] - n
    if not n:
        return text + "；每一檔都沒有填買進成本，所以沒有損益數字"
    pnl = f"未實現損益 {total['pnl']:+,.0f} 元（{total['pnl_pct'] * 100:+.1f}%）"
    if others:
        return text + (f"；其中有填買進成本的 {n} 檔市值 {total['costed_value']:,.0f} 元、成本 {total['cost_value']:,.0f} 元，"
                       f"{pnl}，另外 {others} 檔沒有填成本、不計入損益")
    return text + f"，成本合計 {total['cost_value']:,.0f} 元，{pnl}"


def level_text(lv: dict[str, float]) -> str:
    return "、".join(f"{k}（{LEVELS[k]}）{v:,.2f}" for k, v in lv.items())


def held_days(h: Holding, as_of: date) -> int | None:
    return (as_of - date.fromisoformat(h.bought)).days if h.bought else None
