import io
from datetime import datetime, timezone

import pandas as pd

from conftest import FIXTURES, load_fixture
from twanalyst import store
from twanalyst.context import TAIPEI
from twanalyst.news import StockMatcher
from twanalyst.sources import finmind, fred, gdelt, gpr, polymarket, ptt, tpex, twse


# ---------- 證交所（真實片段） ----------

def test_twse_stock_day_all_filters_watchlist():
    rows = twse.parse_stock_day_all(load_fixture("twse_stock_day_all.json"), {"2330", "0050"})
    by = {r["code"]: r for r in rows}
    assert set(by) == {"2330", "0050"}
    assert by["2330"]["date"] == "2026-12-08" and by["2330"]["close"] == 2130.0
    assert by["2330"]["source"] == "twse_openapi"


def test_twse_fmtqik_and_valuation():
    s = twse.parse_fmtqik(load_fixture("twse_fmtqik.json"))
    assert s["TAIEX"][-1] == ("2026-12-08", 38976.81)
    assert s["TradeValue"][0][0] == "2026-12-01"
    v = twse.parse_bwibbu(load_fixture("twse_bwibbu_all.json"), {"2330"})
    assert v == [{"code": "2330", "date": "2026-12-08", "pe": 21.68, "dividend_yield": 1.03, "pb": 7.89,
                  "source": "twse_openapi"}]


def test_revenue_roc_month_and_fields():
    rows = twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse")
    r = next(x for x in rows if x["code"] == "1101")
    assert r["ym"] == "2026-10" and r["industry"] == "水泥工業" and r["published"] == "2026-11-17"
    assert r["revenue"] == 16357176 and abs(r["yoy"] - 17.828005954078908) < 1e-12


def test_listing_dates_from_both_company_tables():
    rows = twse.parse_listings(load_fixture("twse_t187ap03_L.json"), "twse")
    assert {"code": "2330", "market": "twse", "listed": "1994-09-05"} in rows and len(rows) == 4
    rows = twse.parse_listings(load_fixture("tpex_t187ap03_O.json"), "tpex")       # 上櫃的表是英文欄位
    assert rows[0] == {"code": "1240", "market": "tpex", "listed": "2018-08-08"} and len(rows) == 3
    # 沒有代號、沒有日期、日期認不得的都跳過，不影響其他家
    odd = [{"公司代號": "", "上市日期": "20200102"}, {"公司代號": "1234", "上市日期": ""},
           {"公司代號": "1235", "上市日期": "不適用"}, {"公司代號": " 1236 ", "上市日期": "1090102"}]
    assert twse.parse_listings(odd, "twse") == [{"code": "1236", "market": "twse", "listed": "2020-01-02"}]


def test_twt48u_cash_vs_rights():
    rows = twse.parse_twt48u(load_fixture("twse_twt48u_all.json"), {"2330", "00400A", "1727"})
    by = {r["code"]: r for r in rows}
    assert by["00400A"]["kind"] == "cash_dividend" and by["00400A"]["cash_amount"] == 0.06
    assert by["1727"]["kind"] == "rights" and by["1727"]["cash_amount"] is None  # 現增：無法只靠預告表還原


# ---------- 櫃買中心（真實片段） ----------

def test_tpex_close_quotes_keep_next_reference_price():
    rows = tpex.parse_close_quotes(load_fixture("tpex_close_quotes.json"), {"8942", "6488"})
    by = {r["code"]: r for r in rows}
    assert by["8942"]["date"] == "2026-12-09" and by["8942"]["close"] == 37.30
    assert by["8942"]["ref_next"] == 36.30  # 隔天除息：次日參考價 = 37.30 − 1.00
    assert by["6488"]["ref_next"] == by["6488"]["close"]


def test_tpex_index_gregorian_and_3insti_labels():
    idx = tpex.parse_index(load_fixture("tpex_index.json"))
    assert idx[0] == ("2026-12-01", 317.46)
    s = tpex.parse_3insti_summary(load_fixture("tpex_3insti_summary.json"))
    assert "inst:外資及陸資(不含自營商):net" in s           # 去掉全形空白
    assert "inst:三大法人合計:net" in s                       # 去掉星號
    assert s["inst:投信:net"] == [("2026-12-09", 2395420597.0)]


def test_tpex_exright_and_peratio():
    ev = tpex.parse_exright_daily(load_fixture("tpex_exright_daily.json"), {"8942"})
    assert ev == [{"code": "8942", "date": "2026-12-10", "kind": "exright", "source": "tpex_exright",
                   "before_price": 37.30, "ref_price": 36.30, "cash_amount": 1.0, "note": "除息"}]
    pe = tpex.parse_peratio(load_fixture("tpex_peratio.json"), {"6488"})
    assert len(pe) == 1 and pe[0]["code"] == "6488" and pe[0]["source"] == "tpex_openapi"


# ---------- FRED、GPR、GDELT（真實片段） ----------

def test_fred_csv_skips_missing():
    rows = fred.parse_csv(load_fixture("fred_DGS10.csv"), "DGS10")
    assert ("2026-10-12", None) not in rows and len(rows) == 9
    assert rows[0] == ("2026-10-05", 5.31)


def test_fred_header_mismatch():
    import pytest
    with pytest.raises(ValueError):
        fred.parse_csv("DATE,VALUE\n2020-01-01,1\n", "DGS10")


def test_gpr_parsers_via_stata_roundtrip(tmp_path):
    daily = pd.read_csv(FIXTURES / "gpr_daily_sample.csv", parse_dates=["date"])
    monthly = pd.read_csv(FIXTURES / "gpr_monthly_sample.csv", parse_dates=["month"])
    for df, name in ((daily, "d.dta"), (monthly, "m.dta")):
        df.to_stata(tmp_path / name, write_index=False)
    d = gpr.parse_daily(pd.read_stata(tmp_path / "d.dta"))
    m = gpr.parse_monthly(pd.read_stata(tmp_path / "m.dta"))
    assert d["GPRD"][-1][0] == daily["date"].iloc[-1].strftime("%Y-%m-%d")
    assert m["GPRC_TWN"][0][0] == "2026-08-01" and len(m["GPR"]) == 4


def test_gdelt_drops_partial_today_and_parses():
    vol = load_fixture("gdelt_timelinevolraw.json")
    last = vol["timeline"][0]["data"][-1]["date"]  # 20261209T000000Z
    today = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
    counts, norms = gdelt.parse_volraw(vol, today)
    assert counts and counts[-1][0] < "2026-12-09" and len(counts) == len(norms) == 9
    assert last.startswith("20261209")
    tone = gdelt.parse_tone(load_fixture("gdelt_timelinetone.json"), today)
    assert all(d < "2026-12-09" for d, _ in tone)


def test_gdelt_tolerant_json():
    assert gdelt.load_json_tolerant(b'{"a": "x\x01y"}') == {"a": "x y"}


def test_gdelt_articles_synthetic():
    data = {"articles": [{"url": "https://example.com/a", "title": " Synthetic title ", "seendate": "20261208T010000Z",
                          "domain": "example.com", "language": "English", "sourcecountry": "Taiwan"},
                         {"title": "no url"}]}
    rows = gdelt.parse_articles(data, "tsmc", "2026-12-09T00:00:00+00:00")
    assert len(rows) == 1 and rows[0]["title"] == "Synthetic title" and rows[0]["theme"] == "tsmc"


# ---------- Polymarket、FinMind、PTT（合成資料） ----------

def test_polymarket_binary_filtering():
    data = load_fixture("polymarket_search_synthetic.json")
    out = []
    for ev in data["events"]:
        out += polymarket.binary_markets(ev, 100000, "q", "now")
    assert [m["market_id"] for m in out] == ["1001"]
    m = out[0]
    assert m["prob_yes"] == 0.25 and m["one_week_change"] == 0.03 and m["end_date"] == "2027-01-01"


def test_polymarket_multi_bucket_event_is_capped():
    # 仿「2026 年降息幾次」：一個 99% 的選項加上一堆 0.1% 的選項
    buckets = [{"market_id": str(i), "prob_yes": p, "volume": v}
               for i, (p, v) in enumerate([(0.99, 1e7), (0.001, 9e6), (0.001, 8e6), (0.02, 1e6), (0.001, 5e6)])]
    assert [m["market_id"] for m in polymarket.pick_event_markets(buckets, 2)] == ["0", "3"]
    single = [{"market_id": "x", "prob_yes": 0.005, "volume": 1e5}]  # 單一市場的低機率事件要保留（尾端風險）
    assert polymarket.pick_event_markets(single, 2) == single


def test_finmind_payload_and_parsers():
    import pytest
    with pytest.raises(ValueError):
        finmind.check_payload({"msg": "error", "status": 400, "data": []}, "X")
    prices = finmind.parse_prices([
        {"date": "2025-07-29", "stock_id": "9999", "open": 10, "max": 11, "min": 9, "close": 10.5, "Trading_Volume": 1000},
        {"date": "2025-07-30", "stock_id": "9999", "open": 0, "max": 0, "min": 0, "close": 0, "Trading_Volume": 451},
    ])
    assert [p["date"] for p in prices] == ["2025-07-29"]  # close=0 代表當天無成交價
    ev = finmind.parse_dividend_result([{"date": "2025-06-12", "stock_id": "9999", "before_price": 100.0,
                                         "after_price": 97.0, "stock_and_cache_dividend": 3.0,
                                         "stock_or_cache_dividend": "息"}])
    assert ev[0]["ref_price"] == 97.0 and ev[0]["kind"] == "dividend"
    sp = finmind.parse_split([{"date": "2025-06-18", "stock_id": "9999", "type": "分割", "before_price": 188.0,
                               "after_price": 47.0}, {"date": "2025-06-18", "stock_id": "1111", "after_price": 1}],
                             {"9999"})
    assert len(sp) == 1 and sp[0]["kind"] == "split"
    inst = finmind.parse_total_institutional([{"date": "2025-01-02", "name": "Foreign_Investor", "buy": 300, "sell": 500}])
    assert inst == {"inst:Foreign_Investor:net": [("2025-01-02", -200.0)]}
    mg = finmind.parse_total_margin([{"date": "2025-01-02", "name": "MarginPurchaseMoney", "TodayBalance": 9e10}])
    assert mg == {"margin:MarginPurchaseMoney:TodayBalance": [("2025-01-02", 9e10)]}


def test_ptt_index_parsing_and_counts():
    page = load_fixture("ptt_index_synthetic.html")
    posts, prev = ptt.parse_index(page)
    assert prev == "/bbs/Stock/index100.html"
    assert len(posts) == 4  # 已刪除文章沒有連結、置底文在分隔線後都不算
    matcher = StockMatcher({"2330": ["台積電", "TSMC"], "2317": ["鴻海"]})
    per_day, mentions, bull, bear = ptt.count_mentions(posts, matcher)
    # 最早那天（12/08）可能只抓到部分，不計
    assert dict(per_day) == {"2026-12-09": 3}
    assert mentions["2330"]["2026-12-09"] == 2 and mentions["2317"]["2026-12-09"] == 1
    assert bull == {} and bear == {}


def test_ptt_stance_counts_only_target_posts():
    assert ptt.stance("[標的] 2330 台積電 多") == "bull" and ptt.stance("[標的] 2317 鴻海 空") == "bear"
    assert ptt.stance("[標的] 2330 台積電 多/空 都有可能") is None      # 兩個方向都寫：不算
    assert ptt.stance("[標的] 2330 台積電 討論") is None                 # 沒寫方向
    assert ptt.stance("Re: [標的] 2330 台積電 多") is None               # 回文不算
    assert ptt.stance("[新聞] 台積電 多頭") is None
    matcher = StockMatcher({"2330": ["台積電"], "2317": ["鴻海"]})
    d1, d2 = datetime(2026, 12, 8, 9, tzinfo=TAIPEI), datetime(2026, 12, 9, 9, tzinfo=TAIPEI)
    posts = [(d1, "[標的] 2330 台積電 多"),                   # 最早那天：不計
             (d2, "[標的] 2330 台積電 多"),
             (d2, "[標的] 2317 鴻海 空 （順便提 2330）"),       # 方向算給第一檔（標的本身）
             (d2, "Re: [標的] 2330 台積電 多")]
    per_day, mentions, bull, bear = ptt.count_mentions(posts, matcher)
    assert dict(per_day) == {"2026-12-09": 3}
    assert mentions["2330"]["2026-12-09"] == 3 and mentions["2317"]["2026-12-09"] == 1
    assert bull == {"2330": {"2026-12-09": 1}} and bear == {"2317": {"2026-12-09": 1}}


def test_store_prices_finmind_has_priority(conn):
    store.upsert_prices(conn, [{"code": "1", "date": "2026-01-02", "close": 10.0, "source": "finmind"}])
    store.upsert_prices(conn, [{"code": "1", "date": "2026-01-02", "close": 99.0, "ref_next": 9.5, "source": "tpex_openapi"}])
    r = conn.execute("SELECT close, ref_next, source FROM prices").fetchone()
    assert (r["close"], r["ref_next"], r["source"]) == (10.0, 9.5, "finmind")
    store.upsert_prices(conn, [{"code": "1", "date": "2026-01-05", "close": 11.0, "source": "twse_openapi"}])
    store.upsert_prices(conn, [{"code": "1", "date": "2026-01-05", "close": 11.5, "source": "finmind"}])
    r = conn.execute("SELECT close, source FROM prices WHERE date='2026-01-05'").fetchone()
    assert (r["close"], r["source"]) == (11.5, "finmind")
