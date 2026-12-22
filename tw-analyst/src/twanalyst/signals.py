"""把資料庫裡的原始序列整理成「這週發生了什麼變化」的統計量（純計算，不呼叫 AI）。"""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from twanalyst.config import MacroSeries
from twanalyst.store import Connection, read_df


def load_series(conn: Connection, source: str, series_id: str) -> pd.Series:
    df = read_df(conn, "SELECT date, value FROM series_obs WHERE source=? AND series_id=? AND value IS NOT NULL "
                       "ORDER BY date", (source, series_id))
    if df.empty:
        return pd.Series(dtype=float)
    return pd.Series(df["value"].astype(float).values, index=pd.to_datetime(df["date"]), name=series_id)


def _change(last: float, prev: float | None, transform: str) -> float | None:
    if prev is None or (isinstance(prev, float) and math.isnan(prev)):
        return None
    if transform == "pct":
        return None if prev == 0 else last / prev - 1
    return last - prev


def value_before(s: pd.Series, ts: pd.Timestamp, max_gap_days: int = 7) -> float | None:
    sub = s.loc[:ts]
    if sub.empty or (ts - sub.index[-1]).days > max_gap_days:
        return None
    return float(sub.iloc[-1])


def daily_stats(s: pd.Series, transform: str, as_of: date, lookback_weeks: int = 156,
                smooth_days: int | None = None) -> dict | None:
    """日資料：最新值、1 週與 4 週變化、本週變化相對過去 3 年週變化的 z 分數、3 年百分位、資料延遲天數。"""
    s = s.dropna()
    if s.empty:
        return None
    if smooth_days:
        s = s.rolling(f"{smooth_days}D").mean()
    last_ts = s.index[-1]
    last = float(s.iloc[-1])
    chg1w = _change(last, value_before(s, last_ts - pd.Timedelta(days=7)), transform)
    chg4w = _change(last, value_before(s, last_ts - pd.Timedelta(days=28)), transform)
    weekly = s.resample("W-FRI").last()
    weekly = weekly.iloc[-(lookback_weeks + 1):]
    wchg = (weekly / weekly.shift(1) - 1) if transform == "pct" else weekly.diff()
    wchg = wchg.dropna()
    z = None
    if chg1w is not None and len(wchg) >= 26 and wchg.std() > 0:
        z = float((chg1w - wchg.mean()) / wchg.std())
    window = s.loc[last_ts - pd.Timedelta(weeks=lookback_weeks):]
    pct_rank = float((window <= last).mean()) if len(window) >= 50 else None
    return {"last": last, "last_date": last_ts.date().isoformat(), "chg_1w": chg1w, "chg_4w": chg4w,
            "z_1w": z, "pct_rank_3y": pct_rank, "stale_days": (as_of - last_ts.date()).days,
            "n_weeks_hist": len(wchg)}


def monthly_stats(s: pd.Series, transform: str, as_of: date) -> dict | None:
    s = s.dropna()
    if s.empty:
        return None
    last_ts = s.index[-1]
    last = float(s.iloc[-1])
    # 一定要是「正好上個月」與「正好去年同月」：缺月時回傳 None，不拿更早的月份頂替
    prev = value_before(s, last_ts - pd.DateOffset(months=1), max_gap_days=0)
    yago = value_before(s, last_ts - pd.DateOffset(months=12), max_gap_days=0)
    return {"last": last, "period": last_ts.strftime("%Y-%m"), "prev": prev, "yago": yago,
            "chg_1m": _change(last, prev, transform), "chg_12m": _change(last, yago, transform),
            "stale_days": (as_of - last_ts.date()).days}


def macro_series(conn: Connection, ms: MacroSeries) -> pd.Series:
    """一個總經序列（settings.yaml 的 macro_series）。有 minus 的不存在資料庫裡，當場用兩個序列相減：
    兩邊都有值的日子才算（例如美債 10 年減 2 年利差）。"""
    if ms.minus:
        a, b = (load_series(conn, ms.source, sid) for sid in ms.minus)
        return (a - b).dropna().rename(ms.id)
    return load_series(conn, ms.source, ms.id)


def macro_stats(conn: Connection, ms: MacroSeries, as_of: date, lookback_weeks: int) -> dict | None:
    s = macro_series(conn, ms)
    if ms.freq == "monthly":
        return monthly_stats(s, ms.transform, as_of)
    return daily_stats(s, ms.transform, as_of, lookback_weeks, ms.smooth_days)


def gpr_stats(conn: Connection, as_of: date, lookback_weeks: int) -> dict:
    out: dict = {}
    d = daily_stats(load_series(conn, "gpr", "GPRD"), "diff", as_of, lookback_weeks, smooth_days=7)
    if d:
        out["GPRD"] = d
    for sid in ("GPR", "GPRC_TWN", "GPRC_CHN", "GPRC_USA"):
        s = load_series(conn, "gpr", sid)
        m = monthly_stats(s, "pct", as_of)
        if m:
            window = s.loc[s.index[-1] - pd.DateOffset(years=3):]
            m["pct_rank_3y"] = float((window <= m["last"]).mean()) if len(window) >= 12 else None
            out[sid] = m
    return out


def theme_stats(conn: Connection, key: str, recent_days: int = 7, base_days: int = 90) -> dict | None:
    """新聞熱度 = 符合主題的文章數 ÷ GDELT 當天監測文章總數。比較最近 7 天與之前（最多 90 天）的平均。
    GDELT 偶有整天缺資料的情況，缺的日子不補 0、直接略過。"""
    count = load_series(conn, "gdelt", f"{key}:count")
    norm = load_series(conn, "gdelt", f"{key}:norm")
    tone = load_series(conn, "gdelt", f"{key}:tone")
    if count.empty or norm.empty:
        return None
    df = pd.concat({"count": count, "norm": norm}, axis=1).dropna()
    df = df[df["norm"] > 0]
    if df.empty:
        return None
    share = df["count"] / df["norm"]
    last_ts = share.index[-1]
    recent = share.loc[last_ts - pd.Timedelta(days=recent_days - 1):]
    base = share.loc[last_ts - pd.Timedelta(days=base_days):last_ts - pd.Timedelta(days=recent_days)]
    out = {"last_date": last_ts.date().isoformat(), "recent_days": len(recent), "base_days": len(base),
           "recent_count_avg": float(df["count"].loc[recent.index].mean()),
           "share_recent": float(recent.mean()), "share_base": float(base.mean()) if len(base) else None,
           "ratio": None, "z": None, "tone_recent": None, "tone_base": None}
    if len(base) >= 14 and base.mean() > 0:
        out["ratio"] = float(recent.mean() / base.mean())
        if base.std() > 0:
            out["z"] = float((recent.mean() - base.mean()) / (base.std() / math.sqrt(max(len(recent), 1))))
    if not tone.empty:
        t_recent = tone.loc[last_ts - pd.Timedelta(days=recent_days - 1):last_ts]
        t_base = tone.loc[last_ts - pd.Timedelta(days=base_days):last_ts - pd.Timedelta(days=recent_days)]
        out["tone_recent"] = float(t_recent.mean()) if len(t_recent) else None
        out["tone_base"] = float(t_base.mean()) if len(t_base) else None
    return out


def headlines(conn: Connection, key: str, as_of: date, limit: int, max_age_days: int = 10,
              title_terms: tuple[str, ...] = ()) -> list[dict]:
    """最近的代表性標題。GDELT DOC API 是全文搜尋（含機器翻譯），標題完全沒提到主題的文章
    是被標題以外的內容命中，不適合當代表性標題：有設定 title_terms 時，只留標題含任一詞的文章（不分大小寫）。
    只影響標題清單；熱度計數由 GDELT 端計算，不受影響。"""
    since = (as_of - timedelta(days=max_age_days)).strftime("%Y%m%d")
    rows = conn.execute("SELECT title, seendate, domain, language, sourcecountry, url FROM articles "
                        "WHERE theme=? AND seendate>=? ORDER BY seendate DESC, url", (key, since)).fetchall()
    terms = [t.casefold() for t in title_terms]
    out = []
    for r in rows:
        title = r["title"]
        if not title or (terms and not any(t in title.casefold() for t in terms)):
            continue
        out.append(dict(r))
        if len(out) >= limit:
            break
    return out


def polymarket_rows(conn: Connection, as_of: date) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM pm_markets WHERE active=1 ORDER BY volume DESC, market_id").fetchall()]
    for r in rows:
        s = load_series(conn, "polymarket", r["market_id"])
        prev = value_before(s, pd.Timestamp(as_of - timedelta(days=7)), max_gap_days=3) if not s.empty else None
        if prev is not None:
            r["chg_1w"], r["chg_1w_source"] = r["prob_yes"] - prev, "本機紀錄"
        elif r.get("one_week_change") is not None:
            r["chg_1w"], r["chg_1w_source"] = r["one_week_change"], "Polymarket API"
        else:
            r["chg_1w"], r["chg_1w_source"] = None, None
    return rows


def sum_last(s: pd.Series, n: int) -> tuple[float | None, int, str | None]:
    s = s.dropna()
    if s.empty:
        return None, 0, None
    tail = s.iloc[-n:]
    return float(tail.sum()), len(tail), tail.index[-1].date().isoformat()


def level_change(s: pd.Series, days: int) -> float | None:
    s = s.dropna()
    if s.empty:
        return None
    prev = value_before(s, s.index[-1] - pd.Timedelta(days=days), max_gap_days=7)
    return None if prev in (None, 0) else float(s.iloc[-1] / prev - 1)


def market_stats(conn: Connection) -> dict:
    out: dict = {}
    for key, (src, sid) in {"taiex": ("twse", "TAIEX"), "taiex_tri": ("finmind", "TRI:TAIEX"),
                            "tpex": ("tpex", "TPEX_INDEX"), "tpex_tri": ("finmind", "TRI:TPEx")}.items():
        s = load_series(conn, src, sid)
        if not s.empty:
            out[key] = {"last": float(s.iloc[-1]), "last_date": s.index[-1].date().isoformat(),
                        "first_date": s.index[0].date().isoformat(),
                        "chg_1w": level_change(s, 7), "chg_4w": level_change(s, 28), "n": len(s)}
    tv = load_series(conn, "twse", "TradeValue")
    if len(tv) >= 2:
        out["trade_value"] = {"last": float(tv.iloc[-1]), "last_date": tv.index[-1].date().isoformat(),
                              "avg_prev": float(tv.iloc[-21:-1].mean()), "n_prev": len(tv.iloc[-21:-1])}
    for key, (src, sid) in {"foreign_twse": ("finmind", "inst:Foreign_Investor:net"),
                            "trust_twse": ("finmind", "inst:Investment_Trust:net"),
                            "foreign_tpex": ("tpex", "inst:外資及陸資合計:net"),
                            "trust_tpex": ("tpex", "inst:投信:net")}.items():
        s = load_series(conn, src, sid)
        if not s.empty:
            s5, n5, last = sum_last(s, 5)
            s20, n20, _ = sum_last(s, 20)
            out[key] = {"sum_5": s5, "n_5": n5, "sum_20": s20, "n_20": n20, "last_date": last}
    m = load_series(conn, "finmind", "margin:MarginPurchaseMoney:TodayBalance")
    if not m.empty:
        out["margin"] = {"last": float(m.iloc[-1]), "last_date": m.index[-1].date().isoformat(),
                         "chg_1w": level_change(m, 7), "chg_4w": level_change(m, 28)}
    return out


FUT_INVESTORS = ("Foreign", "Trust", "Dealer")


def _position_stats(s: pd.Series) -> dict | None:
    """最新值、5 個交易日前的值、在過去一年（365 天）裡的百分位（0＝最低）。"""
    s = s.dropna()
    if s.empty:
        return None
    year = s[s.index > s.index[-1] - pd.Timedelta(days=365)]
    prev = s.iloc[-6] if len(s) >= 6 else None
    return {"last": float(s.iloc[-1]), "last_date": s.index[-1].date().isoformat(),
            "prev": None if prev is None else float(prev),
            "prev_date": None if prev is None else s.index[-6].date().isoformat(),
            "pct_1y": float((year <= s.iloc[-1]).mean()), "n_1y": int(len(year))}


def futures_positioning(conn: Connection) -> dict:
    """期貨上的散戶與外資部位（FinMind，2026-12-11 加入；週報的背景資料，不進篩選分數）。

    散戶多空比（小台）＝（散戶多單 − 散戶空單）÷ 小台總未平倉。散戶＝總未平倉扣掉三大法人，
    所以等於（三大法人空單 − 三大法人多單）÷ 總未平倉；正的代表散戶淨偏多。
    外資期貨淨部位＝外資台指期淨未平倉＋小台淨未平倉 ÷ 4（小台一口是大台的四分之一）。
    2026-12-11 用 2020～2026 每週資料檢驗：兩者和之後 4 週大盤報酬都沒有可靠的關係。"""
    out: dict = {}
    total = load_series(conn, "finmind", "fut:MTX:total_oi")
    longs = [load_series(conn, "finmind", f"fut:MTX:{w}:long_oi") for w in FUT_INVESTORS]
    shorts = [load_series(conn, "finmind", f"fut:MTX:{w}:short_oi") for w in FUT_INVESTORS]
    if not total.empty and all(not s.empty for s in longs + shorts):
        df = pd.concat([total.rename("total"), pd.concat(longs, axis=1).sum(axis=1, min_count=3).rename("long"),
                        pd.concat(shorts, axis=1).sum(axis=1, min_count=3).rename("short")], axis=1).dropna()
        df = df[df["total"] > 0]
        st = _position_stats((df["short"] - df["long"]) / df["total"])
        if st:
            out["retail"] = st

    def foreign_net(fid: str) -> pd.Series:
        lo = load_series(conn, "finmind", f"fut:{fid}:Foreign:long_oi")
        sh = load_series(conn, "finmind", f"fut:{fid}:Foreign:short_oi")
        return (lo - sh).dropna()

    tx, mtx = foreign_net("TX"), foreign_net("MTX")
    if not tx.empty:
        both = pd.concat([tx.rename("tx"), mtx.rename("mtx")], axis=1)
        st = _position_stats(both["tx"] + both["mtx"].fillna(0) / 4)
        if st:
            out["foreign"] = st
    return out


def latest_valuation(conn: Connection, code: str) -> dict | None:
    r = conn.execute("SELECT * FROM valuation WHERE code=? ORDER BY date DESC LIMIT 1", (code,)).fetchone()
    return dict(r) if r else None


def latest_revenue(conn: Connection, code: str) -> dict | None:
    r = conn.execute("SELECT * FROM revenue WHERE code=? ORDER BY ym DESC LIMIT 1", (code,)).fetchone()
    return dict(r) if r else None


def upcoming_events(conn: Connection, code: str, as_of: date, days: int = 45) -> list[dict]:
    rows = conn.execute("SELECT date, kind, source, ref_price, cash_amount, note FROM price_events "
                        "WHERE code=? AND date>? AND date<=? ORDER BY date",
                        (code, as_of.isoformat(), (as_of + timedelta(days=days)).isoformat())).fetchall()
    seen, out = set(), []
    for r in rows:
        if r["date"] in seen:
            continue
        seen.add(r["date"])
        out.append(dict(r))
    return out


def industry_revenue(conn: Connection, focus: list[str], min_companies: int = 10, top: int = 3) -> dict:
    """最新一期月營收的產業加總年增率（以加總營收計算，避免小公司比率失真）。"""
    row = conn.execute("SELECT MAX(ym) AS ym FROM revenue").fetchone()
    if not row or not row["ym"]:
        return {}
    ym = row["ym"]

    def agg(period: str) -> pd.DataFrame:
        df = read_df(conn, "SELECT industry, revenue, last_year_revenue FROM revenue WHERE ym=? "
                           "AND revenue IS NOT NULL AND last_year_revenue>0", (period,))
        if df.empty:
            return pd.DataFrame(columns=["n", "revenue", "last_year_revenue", "yoy"])
        g = df.groupby("industry").agg(n=("revenue", "size"), revenue=("revenue", "sum"),
                                       last_year_revenue=("last_year_revenue", "sum"))
        g["yoy"] = g["revenue"] / g["last_year_revenue"] - 1
        return g

    cur = agg(ym)
    prev_ym = (pd.Period(ym, "M") - 1).strftime("%Y-%m")
    prev = agg(prev_ym)
    total_df = read_df(conn, "SELECT SUM(revenue) AS r, SUM(last_year_revenue) AS l, COUNT(*) AS n FROM revenue "
                             "WHERE ym=? AND revenue IS NOT NULL AND last_year_revenue>0", (ym,))
    total = None
    if not total_df.empty and total_df["l"].iloc[0]:
        total = {"yoy": float(total_df["r"].iloc[0] / total_df["l"].iloc[0] - 1), "n": int(total_df["n"].iloc[0])}

    def item(ind: str) -> dict:
        r = cur.loc[ind]
        return {"industry": ind, "yoy": float(r["yoy"]), "n": int(r["n"]),
                "prev_yoy": float(prev.loc[ind, "yoy"]) if ind in prev.index else None}

    big = cur[cur["n"] >= min_companies].sort_values("yoy")
    chosen = list(dict.fromkeys([i for i in focus if i in cur.index] + list(big.index[-top:][::-1]) +
                                list(big.index[:top])))
    return {"ym": ym, "total": total, "items": [item(i) for i in chosen]}


def ptt_stats(conn: Connection, code: str) -> dict | None:
    """近 7 天與之前 28 天，每天標題提到這檔的平均篇數。只有追蹤標的每天都存（沒提到存 0）；
    其他股票只存有提到的日子，所以用「有收集的日子」（posts 序列）補 0。"""
    days = load_series(conn, "ptt", "posts")
    if days.empty:
        return None
    s = load_series(conn, "ptt", f"mention:{code}").reindex(days.index).fillna(0.0)
    last = s.index[-1]
    recent = s.loc[last - pd.Timedelta(days=6):]
    base = s.loc[last - pd.Timedelta(days=34):last - pd.Timedelta(days=7)]
    return {"recent_avg": float(recent.mean()), "base_avg": float(base.mean()) if len(base) else None,
            "recent_days": len(recent), "base_days": len(base), "last_date": last.date().isoformat()}


def finite(x) -> bool:
    return x is not None and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x)))


def np_float(x):
    return float(x) if isinstance(x, (np.floating, np.integer)) else x
