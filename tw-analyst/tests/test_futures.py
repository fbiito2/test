"""期貨上的散戶與外資部位（2026-12-11 加入，週報的背景資料，不進篩選分數）：FinMind 的解析、指標的算法、事實包。
全部離線、合成資料。"""

import pytest

from test_journal_e2e import AS_OF, populate
from twanalyst import factpack, signals, store
from twanalyst.sources import finmind


def inst_row(day, fid, who, lo, sh):
    return {"date": day, "futures_id": fid, "institutional_investors": who,
            "long_open_interest_balance_volume": lo, "short_open_interest_balance_volume": sh}


def test_parse_futures_rows():
    rows = [inst_row("2026-12-08", "MTX", "外資", 1000, 4000), inst_row("2026-12-08", "MTX", "投信", 10, 0),
            inst_row("2026-12-08", "MTX", "自營商", 300, 200), {"date": "2026-12-08", "futures_id": "MTX"}]
    got = finmind.parse_futures_institutional(rows)
    assert got["fut:MTX:Foreign:long_oi"] == [("2026-12-08", 1000.0)] and got["fut:MTX:Foreign:short_oi"] == [("2026-12-08", 4000.0)]
    assert set(got) == {f"fut:MTX:{w}:{s}" for w in ("Foreign", "Trust", "Dealer") for s in ("long_oi", "short_oi")}
    daily = [{"date": "2026-12-08", "contract_date": "202612", "trading_session": "position", "open_interest": 20000},
             {"date": "2026-12-08", "contract_date": "202701", "trading_session": "position", "open_interest": 5000},
             {"date": "2026-12-08", "contract_date": "202612W2", "trading_session": "position", "open_interest": 10},
             {"date": "2026-12-08", "contract_date": "202612/202701", "trading_session": "position", "open_interest": 99},
             {"date": "2026-12-08", "contract_date": "202612", "trading_session": "after_market", "open_interest": 0}]
    assert finmind.parse_futures_total_oi(daily) == [("2026-12-08", 25010.0)]   # 價差與盤後不算


def put_positions(conn, days, total, mtx, tx_foreign):
    """mtx：法人 → (多, 空)，每天一樣；tx_foreign：(多, 空)。"""
    store.upsert_series(conn, "finmind", "fut:MTX:total_oi", [(d, total) for d in days])
    for who, (lo, sh) in mtx.items():
        store.upsert_series(conn, "finmind", f"fut:MTX:{who}:long_oi", [(d, lo) for d in days])
        store.upsert_series(conn, "finmind", f"fut:MTX:{who}:short_oi", [(d, sh) for d in days])
    store.upsert_series(conn, "finmind", "fut:TX:Foreign:long_oi", [(d, tx_foreign[0]) for d in days])
    store.upsert_series(conn, "finmind", "fut:TX:Foreign:short_oi", [(d, tx_foreign[1]) for d in days])
    conn.commit()


def test_retail_ratio_and_foreign_net(conn):
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
    put_positions(conn, days, 20000.0, {"Foreign": (1000, 4000), "Trust": (10, 0), "Dealer": (300, 200)}, (12000, 100000))
    # 最後一天外資小台空單少一點：散戶多空比＝（法人空 − 法人多）÷ 總未平倉
    store.upsert_series(conn, "finmind", "fut:MTX:Foreign:short_oi", [("2026-12-08", 3000.0)])
    conn.commit()
    fs = signals.futures_positioning(conn)
    r = fs["retail"]
    assert r["last"] == pytest.approx((3200 - 1310) / 20000) and r["prev"] == pytest.approx((4200 - 1310) / 20000)
    assert r["last_date"] == "2026-12-08" and r["prev_date"] == "2026-12-01" and r["pct_1y"] == pytest.approx(1 / 6)
    f = fs["foreign"]
    assert f["last"] == pytest.approx((12000 - 100000) + (1000 - 3000) / 4) and f["n_1y"] == 6
    # 少一個法人的資料：那天不算（不能把缺的當 0）
    assert signals.futures_positioning(store.connect(":memory:")) == {}


def test_facts_say_it_is_background_only(conn, cfg):
    populate(conn, cfg)
    days = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08"]
    put_positions(conn, days, 20000.0, {"Foreign": (1000, 4000), "Trust": (10, 0), "Dealer": (300, 200)}, (12000, 100000))
    fp = factpack.build_global(conn, cfg, AS_OF, None)
    texts = [f.text for f in fp.facts if f.text.startswith("[期貨]")]
    assert len(texts) == 2 and all(f.cat == "market" for f in fp.facts if f.text.startswith("[期貨]"))
    # （法人空 4,200 − 法人多 1,310）÷ 20,000 ＝ 14.45%；每天都一樣，所以在過去一年裡是 100%
    assert texts[0].startswith("[期貨] 散戶多空比（小台，FinMind，2026-12-08）+14.4%（正的代表散戶淨偏多），5 個交易日前 +14.4%；"
                               "在過去一年裡的百分位 100%")
    assert texts[1].startswith("[期貨] 外資台指期淨未平倉（大台口數，小台折成四分之一，FinMind，2026-12-08）-88,750 口")
    assert all("沒有可靠的關係，只當背景，不是訊號" in t for t in texts)
    assert {m["key"] for m in fp.sections["market"]} >= {"retail_futures", "foreign_futures"}
