"""還原報酬計算（全部為合成價格）。"""

import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from twanalyst.prices import base_rate, compute_series


def prices(rows, source="finmind"):
    df = pd.DataFrame(rows, columns=["date", "close", "ref_next"] if len(rows[0]) == 3 else ["date", "close"])
    if "ref_next" not in df:
        df["ref_next"] = None
    df["source"] = source
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")


def test_dividend_event_uses_reference_price():
    p = prices([("2026-06-10", 100.0), ("2026-06-11", 98.0), ("2026-06-12", 99.0)])
    ev = [{"date": "2026-06-11", "kind": "dividend", "source": "finmind", "ref_price": 97.0}]
    ps = compute_series("X", p, ev)
    r = ps.daily["ret"].tolist()
    assert math.isnan(r[0])
    assert r[1] == pytest.approx(98 / 97 - 1)          # 未還原會是 −2%
    assert r[2] == pytest.approx(99 / 98 - 1)
    assert ps.daily["index"].iloc[-1] == pytest.approx((98 / 97) * (99 / 98))
    assert ps.warnings == []


def test_split_during_suspension_maps_to_resumption_day():
    p = prices([("2025-06-10", 188.65), ("2025-06-18", 47.50)])
    ev = [{"date": "2025-06-11", "kind": "split", "source": "finmind", "ref_price": 47.16}]
    ps = compute_series("0050", p, ev)
    assert ps.daily["ret"].iloc[1] == pytest.approx(47.50 / 47.16 - 1)


def test_missing_event_is_flagged_not_used():
    p = prices([("2025-06-10", 188.65), ("2025-06-18", 47.50), ("2025-06-19", 48.0)])
    ps = compute_series("0050", p, [])
    assert math.isnan(ps.daily["ret"].iloc[1])
    assert any("超過" in w for w in ps.warnings)
    assert ps.daily["index"].iloc[-1] == pytest.approx(48.0 / 47.5)  # 缺值當 0，後續照常累積


def test_twse_cash_dividend_from_forecast_table():
    p = prices([("2026-12-09", 37.30), ("2026-12-10", 36.50)], source="twse_openapi")
    ev = [{"date": "2026-12-10", "kind": "cash_dividend", "source": "twse_twt48u", "ref_price": None, "cash_amount": 1.0}]
    ps = compute_series("X", p, ev)
    assert ps.daily["ret"].iloc[1] == pytest.approx(36.50 / 36.30 - 1)
    assert ps.unadjusted_note and "OpenAPI" in ps.unadjusted_note


def test_tpex_next_reference_price_without_event_rows():
    p = prices([("2026-12-09", 37.30, 36.30), ("2026-12-10", 36.50, 36.50)], source="tpex_openapi")
    ps = compute_series("8942", p, [])
    assert ps.daily["ret"].iloc[1] == pytest.approx(36.50 / 36.30 - 1)


def test_event_priority_and_unusable_rights_warning():
    p = prices([("2026-07-01", 100.0), ("2026-07-02", 95.0), ("2026-07-03", 96.0), ("2026-07-06", 90.0)])
    ev = [{"date": "2026-07-02", "kind": "exright", "source": "tpex_exright", "ref_price": 90.0},
          {"date": "2026-07-02", "kind": "dividend", "source": "finmind", "ref_price": 94.0},
          {"date": "2026-07-06", "kind": "rights", "source": "twse_twt48u", "note": "權"}]
    ps = compute_series("X", p, ev)
    assert ps.daily["ret"].iloc[1] == pytest.approx(95 / 94 - 1)     # FinMind 優先
    assert ps.daily["ret"].iloc[3] == pytest.approx(90 / 96 - 1)     # 缺參考價：未還原
    assert any("缺少參考價" in w for w in ps.warnings)


# ---------- 全市場篩選用的未還原收盤價：超過漲跌停的非事件日 ----------

LISTED = "2020-01-02"   # 早就上市櫃：整段資料都有漲跌幅限制


def always_open(day):
    return True


def limited(rows, events=(), is_open=always_open, listed=LISTED, source="universe", code="X"):
    return compute_series(code, prices(rows, source=source), list(events), is_open=is_open, listed=listed)


def test_unexplained_move_beyond_the_price_limit_is_dropped_for_universe_rows():
    # 11-11 收 31.0，停止買賣到 11-23 恢復、收 34.85（減資）；中間那幾天別檔都有行情
    rows = [("2026-11-10", 30.8), ("2026-11-11", 31.0), ("2026-11-23", 34.85), ("2026-11-24", 35.0)]
    ps = limited(rows, code="1808")
    r = ps.daily["ret"]
    assert math.isnan(r.iloc[2]) and r.iloc[3] == pytest.approx(35.0 / 34.85 - 1)
    assert ps.daily["index"].iloc[2] == pytest.approx(31.0 / 30.8)             # 那一天不計漲跌，不是 +12.4%
    assert [w for w in ps.warnings if "1808 2026-11-23" in w and "+12.4%" in w and "超過漲跌停幅度" in w]

    # 查得到減資事件：用參考價算，是 −3.9%，沒有警示
    ev = [{"date": "2026-11-23", "kind": "capital_reduction", "source": "finmind", "ref_price": 36.25}]
    ps = limited(rows, ev, code="1808")
    assert ps.daily["ret"].iloc[2] == pytest.approx(34.85 / 36.25 - 1) and not ps.warnings


def test_price_limit_rule_keeps_moves_at_the_limit_and_widens_over_days_nobody_traded():
    ps = limited([("2026-11-11", 100.0), ("2026-11-12", 110.0), ("2026-11-13", 99.0)])
    assert ps.daily["ret"].tolist()[1:] == pytest.approx([0.10, -0.10]) and not ps.warnings

    # 11-12 全市場都沒有行情（休市，或那天沒收到快照）：兩個交易日最多 +21%、−19%
    def missed(day):
        return day != pd.Timestamp("2026-11-12")
    up = [("2026-11-11", 100.0), ("2026-11-13", 120.0)]
    down = [("2026-11-11", 100.0), ("2026-11-13", 80.0)]
    assert limited(up, is_open=missed).daily["ret"].iloc[1] == pytest.approx(0.20)
    assert math.isnan(limited(down, is_open=missed).daily["ret"].iloc[1])      # −20% 超過兩個跌停
    # 同樣的價格，但 11-12 別檔有行情＝只有這一檔停止買賣：不放寬
    assert math.isnan(limited(up).daily["ret"].iloc[1])


def test_price_limit_rule_starts_on_the_sixth_trading_day_after_listing():
    # 興櫃兩天（沒有漲跌幅限制）→ 11-04 上市，前五個交易日也沒有限制 → 第六個交易日（11-11）起才有
    rows = [("2026-11-02", 50.0), ("2026-11-03", 60.0),                                    # 興櫃：+20% 是真的
            ("2026-11-04", 90.0), ("2026-11-05", 105.0), ("2026-11-06", 90.0), ("2026-11-09", 100.0), ("2026-11-10", 115.0),
            ("2026-11-11", 135.0), ("2026-11-12", 140.0)]
    ps = limited(rows, listed="2026-11-04")
    r = ps.daily["ret"]
    assert r.iloc[1:7].tolist() == pytest.approx([0.2, 0.5, 105 / 90 - 1, 90 / 105 - 1, 100 / 90 - 1, 0.15])
    assert math.isnan(r.iloc[7]) and r.iloc[8] == pytest.approx(140 / 135 - 1)
    assert len(ps.warnings) == 1 and "2026-11-11" in ps.warnings[0]

    # 資料從上市第三個交易日（11-06）才開始：只剩三天沒有限制
    late = limited(rows[4:], listed="2026-11-04")
    assert late.daily["ret"].iloc[1:3].tolist() == pytest.approx([100 / 90 - 1, 0.15]) and math.isnan(late.daily["ret"].iloc[3])
    # 上市很久以後才有資料：第一筆起就有限制
    old = limited([("2026-11-10", 100.0), ("2026-11-11", 115.0)])
    assert math.isnan(old.daily["ret"].iloc[1])


def test_price_limit_rule_needs_a_calendar_and_a_listing_date_and_leaves_tracked_rows_alone():
    rows = [("2026-11-11", 100.0), ("2026-11-12", 115.0)]
    assert limited(rows, is_open=None).daily["ret"].iloc[1] == pytest.approx(0.15)
    assert limited(rows, listed=None).daily["ret"].iloc[1] == pytest.approx(0.15)   # 查不到上市櫃日期：不套用
    # 追蹤標的的完整資料（可能是沒有漲跌幅限制的 ETF）不套用
    ps = limited(rows, source="finmind", code="00631L")
    assert ps.daily["ret"].iloc[1] == pytest.approx(0.15) and not ps.warnings
    # 超過 50% 的仍然照原本的規則處理（訊息不同）
    assert ["超過 ±50%" in w for w in limited([("2026-11-11", 100.0), ("2026-11-12", 160.0)]).warnings] == [True]


def test_trailing_returns_and_tolerance():
    days = pd.bdate_range("2026-01-01", "2026-03-31")
    p = prices([(d.date().isoformat(), 100 * 1.001 ** i) for i, d in enumerate(days)])
    ps = compute_series("X", p, [])
    assert ps.last_date == date(2026, 3, 31)
    r4 = ps.trailing_return(28)
    assert r4 == pytest.approx(1.001 ** 20 - 1, rel=1e-9)
    assert ps.ret_between(date(2025, 1, 1), date(2026, 3, 31)) is None  # 起點沒有資料


def test_base_rate_counts_positive_windows():
    days = pd.bdate_range("2023-01-02", "2026-12-04")
    up = prices([(d.date().isoformat(), 100 * 1.0005 ** i) for i, d in enumerate(days)])
    br, n = base_rate(compute_series("U", up, []), 4, 156)
    assert br == 1.0 and n >= 150
    rng = np.random.default_rng(0)
    short = prices([(d.date().isoformat(), 100 + rng.normal()) for d in days[-100:]])
    br2, n2 = base_rate(compute_series("S", short, []), 4, 156)
    assert br2 is None and n2 < 52
