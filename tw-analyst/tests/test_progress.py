"""沒有 FinMind、只靠每天收集 OpenAPI 快照時：累積進度、漏收的交易日、基準率不足時的說明與判斷驗證（全部離線、合成資料）。"""

from datetime import date

import numpy as np
import pandas as pd

from twanalyst import cli, factpack, journal, progress, store
from twanalyst.prices import price_series
from twanalyst.report import render
from twanalyst.synthesize import SYSTEM_STOCKS

AS_OF = date(2026, 12, 9)
MISSED = ["2026-11-20", "2026-11-25"]  # 2330 這兩天沒有收集到


def ds(d) -> str:
    return d.strftime("%Y-%m-%d")


def populate_snapshots(conn) -> list[pd.Timestamp]:
    """約 7 個月的每日快照：加權指數當交易日曆，2330 少兩天，6488 有價格但沒有櫃買指數；那斯達克有長期資料。"""
    rng = np.random.default_rng(3)
    days = pd.bdate_range("2026-05-04", "2026-12-08")
    store.upsert_series(conn, "twse", "TAIEX", [(ds(d), 20000.0 + i) for i, d in enumerate(days)])
    px = 1000 * np.cumprod(1 + rng.normal(0.0005, 0.015, len(days)))
    store.upsert_prices(conn, [{"code": "2330", "date": ds(d), "close": round(float(v), 1), "source": "twse_openapi"}
                               for d, v in zip(days, px) if ds(d) not in MISSED])
    store.upsert_prices(conn, [{"code": "6488", "date": ds(d), "close": 400.0 + i % 7, "ref_next": 400.0 + i % 7,
                                "source": "tpex_openapi"} for i, d in enumerate(days[-30:])])
    long_days = pd.bdate_range("2023-01-02", "2026-12-08")
    nasdaq = 12000 * np.cumprod(1 + rng.normal(0.0004, 0.012, len(long_days)))
    store.upsert_series(conn, "fred", "NASDAQCOM", [(ds(d), float(v)) for d, v in zip(long_days, nasdaq)])
    conn.commit()
    return list(days)


def test_missing_days_only_inside_collected_range():
    cal = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
    assert progress.missing_days(["2026-12-02", "2026-12-04", "2026-12-07"], cal) == ["2026-12-03"]
    assert progress.missing_days(["2026-12-02"], cal) == []  # 之前還沒開始收集、之後可能尚未公布：都不算
    assert progress.missing_days([], cal) == [] and progress.missing_days(["2026-12-02"], []) == []


def test_accumulation_counts_and_thresholds(conn, cfg):
    days = populate_snapshots(conn)
    prog = progress.accumulation(conn, cfg)
    rows = {r["code"]: r for r in prog["targets"]}

    r = rows["2330"]
    weeks = len({d.to_period("W-FRI") for d in days})
    assert r["days"] == len(days) - len(MISSED) and r["missing"] == MISSED and r["has_calendar"]
    assert r["first"] == "2026-05-04" and r["last"] == "2026-12-08" and r["weeks"] == weeks
    assert r["windows"] == weeks - prog["horizon_weeks"]          # 每個週資料點往後 4 週一個視窗
    assert r["sensitivity_weeks"] == weeks - 1                    # 週報酬要兩個相鄰的點；那斯達克資料完整
    assert r["hypotheses_ready"] == 0
    assert any(f.startswith("外資買賣超") and f.endswith("來源 finmind") for f in r["factors_without_data"])

    assert rows["6488"]["days"] == 30 and not rows["6488"]["has_calendar"]  # 沒有櫃買指數：無法檢查漏收
    assert rows["2317"]["days"] == 0

    # 以最慢的有資料標的（6488 只有 30 天）估計剩餘週數
    w6488 = rows["6488"]["weeks"]
    assert progress.weeks_left(prog) == (52 + 1 - w6488, 52 + 4 - w6488)

    text = "\n".join(progress.lines(prog))
    assert "漏收的交易日" in text and "2330 2026-11-20、2026-11-25" in text
    assert "「?」" in text and f"{weeks - 1}/52" in text and "2317 鴻海" in text
    header, row = progress.lines(prog)[:2]
    assert progress._width(header) == progress._width(row)  # 中文寬度對齊


def test_weeks_left_counts_the_startup_weeks():
    """只收集 1 週時：歷史檢驗還要 52 週（第 53 個點才有 52 個週報酬）、基準率還要 55 週（第 56 個點才有 52 個視窗）。"""
    prog = {"min_weeks": 52, "min_windows": 52, "horizon_weeks": 4,
            "targets": [{"days": 3, "weeks": 1, "sensitivity_weeks": 0, "windows": 0}]}
    assert progress.weeks_left(prog) == (52, 55)
    prog["targets"][0].update(weeks=60, sensitivity_weeks=50, windows=40)  # 中間有整週漏收：以實際數量計
    assert progress.weeks_left(prog) == (2, 12)


def test_factpack_and_report_show_gaps_and_progress(conn, cfg):
    populate_snapshots(conn)
    fp = factpack.build(conn, cfg, AS_OF)
    assert any("台積電(2330) 有 2 個交易日沒有收盤價" in w and "2026-11-20" in w for w in fp.warnings)
    s2330 = next(f.text for f in fp.facts if f.text.startswith("[價格] 台積電(2330)"))
    assert "基準率尚無（只有" in s2330 and "需 52 個" in s2330
    assert "距已收集的" in s2330 and "52 週還原高點" not in s2330  # 不滿一年：高點只涵蓋已收集期間
    assert fp.sections["progress"]["targets"][1]["code"] == "2330"

    md = render(cfg, fp, None, None, None, dry_run=True)
    assert "### 資料累積進度" in md and "漏收的交易日" in md and "2330 台積電" in md


def test_status_prints_progress_and_next_due(cfg, capsys):
    c = store.connect(cfg.database)
    populate_snapshots(c)
    c.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-12-05', 0)")
    journal.record_predictions(c, 1, [{"code": "2330", "prob_up": 0.55, "base_rate": None, "start_date": "2026-12-04"}], 4)
    c.close()
    assert cli.main(["--config-dir", str(cfg.config_dir), "--data-dir", str(cfg.data_dir),
                     "--reports-dir", str(cfg.reports_dir), "status"]) == 0
    out = capsys.readouterr().out
    assert "固定追蹤標的的資料累積" in out and "2330 2026-11-20" in out
    assert "待驗證 1 筆；最早 2027-01-01 期滿" in out


def test_scoring_without_base_rate_is_against_half(conn, cfg):
    days = pd.bdate_range("2026-10-01", "2026-12-08")
    store.upsert_prices(conn, [{"code": "2330", "date": ds(d), "close": 100.0 if d < pd.Timestamp("2026-11-20") else 90.0,
                                "source": "twse_openapi"} for d in days])
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-10-31', 0)")
    journal.record_predictions(conn, 1, [{"code": "2330", "prob_up": 0.7, "base_rate": None, "start_date": "2026-10-30"}], 4)
    assert journal.next_due(conn) == "2026-11-27"
    [s] = journal.score_pending(conn)
    assert s["up"] == 0 and s["base_brier"] == 0.25  # 沒有基準率：和 0.5 比較
    assert journal.next_due(conn) is None
    o = journal.track_record(conn, (0.45, 0.55))["overall"]
    assert o["n_vs_half"] == 1

    fp = factpack.build(conn, cfg, AS_OF)
    assert any("以 0.5 比較" in f.text for f in fp.facts if f.id.startswith("J"))
    md = render(cfg, fp, None, None, None, dry_run=True)
    assert "和固定 0.5 比較" in md and "獨立樣本比筆數少" in md
    assert price_series(conn, "2330").unadjusted_note  # 只有快照資料時會註明


def test_prompt_explains_missing_base_rate_and_untested_hypotheses():
    assert "基準率為 null" in SYSTEM_STOCKS and "以 0.5 為錨點" in SYSTEM_STOCKS
    assert "「資料不足」" in SYSTEM_STOCKS and "未經驗證的假設" in SYSTEM_STOCKS
