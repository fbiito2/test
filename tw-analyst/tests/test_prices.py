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
