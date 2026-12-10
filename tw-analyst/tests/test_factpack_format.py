"""事實包與報告的數字格式：係數不被四捨五入成 0、資料不夠長時說明原因。"""

from datetime import date

import pandas as pd

from twanalyst import factpack, store
from twanalyst.factpack import sig
from twanalyst.report import render


def test_sig_keeps_small_coefficients():
    assert sig(2.02e-05) == "+2.02e-05"
    assert sig(0.755) == "+0.755"
    assert sig(-0.0043) == "-0.0043"
    assert sig(1167.2, 4, False) == "1167"
    assert sig(None) == "—" and sig(float("nan")) == "—"


def test_market_fact_explains_short_history_and_table_has_effect_column(conn, cfg):
    days = pd.bdate_range("2026-12-01", "2026-12-09")  # 只有 7 個交易日：算得出 1 週、算不出 4 週
    store.upsert_series(conn, "twse", "TAIEX", [(d.strftime("%Y-%m-%d"), 38000.0 + i) for i, d in enumerate(days)])
    fp = factpack.build(conn, cfg, date(2026, 12, 10))
    text = next(f.text for f in fp.facts if "加權指數（證交所）" in f.text)
    assert "1週 +0.0%" in text  # 12/09 對 12/02：38006 / 38001 − 1
    assert "4週 —（資料從 2026-12-01 開始，還不到 4 週）" in text
    md = render(cfg, fp, None, None, None, dry_run=True)
    assert "| 標的 | 因子 | 假設 | β | 1σ影響 | t | 相關 | 週數 | 結果 | 事實 |" in md
