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


def test_exposure_fact_says_when_latest_week_is_incomplete(conn, cfg):
    """外資買賣超是週加總：那週只有部分日子的資料時要說資料只到哪天，不能當成整週來看。
    「這週還沒過完」只在今天（as_of 12/10，週四）還在那週裡時才加。"""
    def fact_0050():
        fp = factpack.build(conn, cfg, date(2026, 12, 10))
        [text] = [f.text for f in fp.facts if "[曝險假設] 外資買賣超週加總" in f.text and "(0050)" in f.text]
        return text

    def add(start, end):  # 每天 100 億元
        days = pd.bdate_range(start, end)
        store.upsert_series(conn, "finmind", "inst:Foreign_Investor:net", [(d.strftime("%Y-%m-%d"), 1e10) for d in days])

    add("2026-11-30", "2026-12-01")  # 12/04 那週已過，但資料只到週二
    text = fact_0050()
    assert "最近一週因子值 +200（2026-12-04 當週，資料只到 2026-12-01）" in text and "還沒過完" not in text
    add("2026-12-02", "2026-12-04")
    assert "最近一週因子值 +500（2026-12-04 當週）" in fact_0050()
    add("2026-12-07", "2026-12-09")
    assert "最近一週因子值 +300（2026-12-11 當週，資料只到 2026-12-09，這週還沒過完）" in fact_0050()
