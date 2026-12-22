"""統計量與歷史敏感度（合成序列＋真實營收片段）。"""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from conftest import load_fixture
from twanalyst import signals, store
from twanalyst.config import Factor
from twanalyst.prices import compute_series
from twanalyst.sensitivity import factor_data, factor_weekly, ols, run, verdict
from twanalyst.sources import tpex, twse


def daily(start, end, f):
    days = pd.bdate_range(start, end)
    return pd.Series([f(i) for i in range(len(days))], index=days, dtype=float)


def test_daily_stats_changes_and_percentile():
    s = daily("2023-01-02", "2026-12-04", lambda i: 3.0 + 0.001 * i)
    st = signals.daily_stats(s, "diff", date(2026, 12, 9))
    assert st["last_date"] == "2026-12-04"
    assert st["chg_1w"] == pytest.approx(0.005)          # 5 個交易日
    assert st["chg_4w"] == pytest.approx(0.020)
    assert st["pct_rank_3y"] == 1.0                       # 單調上升：位於最高
    assert st["stale_days"] == 5


def test_monthly_stats_yoy():
    idx = pd.date_range("2024-01-01", "2026-10-01", freq="MS")
    s = pd.Series(np.linspace(300, 333, len(idx)), index=idx)
    st = signals.monthly_stats(s, "pct", date(2026, 12, 9))
    assert st["period"] == "2026-10"
    assert st["chg_12m"] == pytest.approx(s.iloc[-1] / s.loc["2025-10-01"] - 1)


def test_monthly_stats_does_not_bridge_missing_month():
    # 仿美國 CPI 缺一個月（2025 年 10 月沒有公布）：上月缺值時「較上月」應為無法計算，而不是拿兩個月前比較
    idx = pd.date_range("2024-09-01", "2025-12-01", freq="MS").drop(pd.Timestamp("2025-11-01"))
    s = pd.Series(np.arange(len(idx), dtype=float) + 100, index=idx)
    st = signals.monthly_stats(s, "pct", date(2026, 1, 15))
    assert st["period"] == "2025-12" and st["prev"] is None and st["chg_1m"] is None
    assert st["yago"] == s.loc["2024-12-01"] and st["chg_12m"] == pytest.approx(s.iloc[-1] / st["yago"] - 1)


def test_theme_stats_ratio_with_gaps(conn):
    days = pd.date_range("2026-09-01", "2026-12-08")
    keep = [d for d in days if not ("2026-10-01" <= d.strftime("%Y-%m-%d") <= "2026-10-05")]  # 模擬 GDELT 缺資料
    count = [(d.strftime("%Y-%m-%d"), 300.0 if d >= pd.Timestamp("2026-12-02") else 100.0) for d in keep]
    norm = [(d.strftime("%Y-%m-%d"), 100000.0) for d in keep]
    store.upsert_series(conn, "gdelt", "k:count", count)
    store.upsert_series(conn, "gdelt", "k:norm", norm)
    st = signals.theme_stats(conn, "k")
    assert st["recent_days"] == 7 and st["ratio"] == pytest.approx(3.0)
    assert st["base_days"] < 83  # 缺的日子不補 0


def test_industry_revenue_uses_summed_revenue(conn):
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse"))
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("tpex_t187ap05_O.json"), "tpex"))
    out = signals.industry_revenue(conn, ["半導體業"], min_companies=1)
    assert out["ym"] == "2026-10"
    semi = next(i for i in out["items"] if i["industry"] == "半導體業")
    rows = conn.execute("SELECT SUM(revenue) r, SUM(last_year_revenue) l, COUNT(*) n FROM revenue "
                        "WHERE industry='半導體業' AND last_year_revenue>0").fetchone()
    assert semi["yoy"] == pytest.approx(rows["r"] / rows["l"] - 1) and semi["n"] == rows["n"]


def test_ols_matches_numpy():
    rng = np.random.default_rng(1)
    x = rng.normal(size=200)
    y = 0.5 * x + rng.normal(scale=0.3, size=200)
    beta, t, corr = ols(x, y)
    assert beta == pytest.approx(np.polyfit(x, y, 1)[0])
    assert corr == pytest.approx(np.corrcoef(x, y)[0, 1])
    assert t > 10


def test_verdict_rules():
    assert verdict(1, 0.5, 3.0, 100, 52) == "支持"
    assert verdict(1, 0.5, 1.0, 100, 52) == "方向一致但不顯著"
    assert verdict(-1, 0.5, 3.0, 100, 52) == "與假設相反"
    assert verdict(-1, 0.5, 1.0, 100, 52) == "相反但不顯著"
    assert verdict(0, -0.5, -2.5, 100, 52) == "資料顯示負向（顯著）"
    assert verdict(1, 0.5, 3.0, 40, 52) == "資料不足"


def test_sensitivity_end_to_end(conn, cfg):
    rng = np.random.default_rng(2)
    days = pd.bdate_range("2023-01-02", "2026-12-04")
    nasdaq = 10000 * np.cumprod(1 + rng.normal(0, 0.01, len(days)))
    store.upsert_series(conn, "finmind", "NASDAQ", [(d.strftime("%Y-%m-%d"), float(v)) for d, v in zip(days, nasdaq)])
    f = Factor("nasdaq", "那斯達克週報酬", "finmind", "NASDAQ", "pct", "last")
    xw = factor_weekly(conn, f)
    # 合成標的：週報酬 = 1.5 × 那斯達克週報酬 + 雜訊，換算成日價格（每週五一筆）
    weekly = (1 + 1.5 * xw + rng.normal(0, 0.005, len(xw))).cumprod() * 100
    p = pd.DataFrame({"close": weekly.values, "ref_next": None, "source": "finmind"}, index=weekly.index)
    series = {"2330": compute_series("2330", p, [])}
    res = [r for r in run(conn, cfg, series) if r.code == "2330" and r.factor == "nasdaq"]
    assert len(res) == 1 and res[0].sign == 1
    assert res[0].beta == pytest.approx(1.5, abs=0.1) and res[0].verdict == "支持"
    assert res[0].n == 156  # lookback_weeks
    # 1σ影響 = β × 迴歸樣本中因子週變化的標準差
    sample = pd.concat({"x": xw, "y": series["2330"].weekly_returns()}, axis=1).dropna().iloc[-156:]
    assert res[0].x_sd == pytest.approx(sample["x"].std(ddof=1))
    assert res[0].effect_1sd == pytest.approx(res[0].beta * res[0].x_sd)
    other = [r for r in run(conn, cfg, series) if r.code == "2317"]
    assert all(r.verdict == "資料不足" for r in other)


def test_factor_weekly_scale(conn):
    """外資買賣超原始單位是元；scale=1e-8 換成億元，週加總後再計算。"""
    days = pd.bdate_range("2026-11-23", "2026-12-04")
    store.upsert_series(conn, "finmind", "inst:Foreign_Investor:net", [(d.strftime("%Y-%m-%d"), 1e10) for d in days])
    raw = Factor("ff", "外資", "finmind", "inst:Foreign_Investor:net", "level", "sum")
    scaled = Factor("ff", "外資（億元）", "finmind", "inst:Foreign_Investor:net", "level", "sum", scale=1e-8)
    assert list(factor_weekly(conn, raw)) == [5e10, 5e10]
    assert list(factor_weekly(conn, scaled)) == pytest.approx([500.0, 500.0])


def test_factor_data_reports_last_observation_of_latest_week(conn):
    """W-FRI 的最後一週只有週一到週三：週加總只加了三天，回報的日期停在週三。"""
    days = pd.bdate_range("2026-11-30", "2026-12-09")
    store.upsert_series(conn, "finmind", "inst:Foreign_Investor:net", [(d.strftime("%Y-%m-%d"), 1e10) for d in days])
    f = Factor("ff", "外資（億元）", "finmind", "inst:Foreign_Investor:net", "level", "sum", scale=1e-8)
    x, last = factor_data(conn, f)
    assert list(x.index.date) == [date(2026, 12, 4), date(2026, 12, 11)]
    assert list(x) == pytest.approx([500.0, 300.0]) and last == "2026-12-09"
    # 前一週沒資料時最新一週的變化算不出來；回報的日期跟著回到最後一個算得出變化的那週
    g = Factor("lvl", "水準", "finmind", "X", "diff", "last")
    store.upsert_series(conn, "finmind", "X", [("2026-11-20", 1.0), ("2026-11-27", 2.0), ("2026-12-09", 5.0)])
    x, last = factor_data(conn, g)
    assert list(x.index.date) == [date(2026, 11, 27)] and last == "2026-11-27"


def test_headlines_title_terms(conn):
    def art(url, title, day):
        return {"theme": "taiwan_strait", "url": url, "title": title, "seendate": f"202612{day:02d}T010000Z",
                "domain": "example.com", "language": "Chinese", "sourcecountry": "Taiwan", "fetched_at": "x"}
    store.upsert_articles(conn, [art("u1", "前十月我国软件业务收入超13万亿元", 9), art("u2", "台海局勢升溫", 8),
                                 art("u3", "Germany ties with TAIWAN not up to China", 7), art("u4", "福建对非洲贸易创新高", 6),
                                 art("u5", "王義雄觀點：台灣不和談", 5), art("u6", "", 4)])
    as_of = date(2026, 12, 10)
    assert [h["url"] for h in signals.headlines(conn, "taiwan_strait", as_of, 10)] == ["u1", "u2", "u3", "u4", "u5"]
    terms = ("Taiwan", "台灣", "台海")
    assert [h["url"] for h in signals.headlines(conn, "taiwan_strait", as_of, 10, title_terms=terms)] == ["u2", "u3", "u5"]
    # 篩選後才取前 N 篇：被濾掉的文章不佔名額
    assert [h["url"] for h in signals.headlines(conn, "taiwan_strait", as_of, 2, title_terms=terms)] == ["u2", "u3"]
