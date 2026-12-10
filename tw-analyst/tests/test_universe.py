"""全市場篩選用的資料：名單怎麼排、每日行情與估值怎麼存、向 FinMind 補歷史股價（含額度用完）、處置股。全部離線。"""

import math
from datetime import date, timedelta

import pandas as pd
import pytest

from conftest import FakeFinMind, FakeResp, load_fixture, with_local
from test_journal_e2e import AS_OF, END, ds, populate, populate_universe
from twanalyst import collect as collect_mod
from twanalyst import store, universe
from twanalyst.context import Context
from twanalyst.http import HttpError
from twanalyst.prices import price_series
from twanalyst.sources import PartialFailure, finmind, tpex, twse

DAYS = pd.bdate_range(end=END, periods=100)
HISTORY_START = (AS_OF - timedelta(weeks=170)).isoformat()


def company(code: str, market: str = "twse", industry: str = "甲產業") -> dict:
    return {"code": code, "ym": "2026-10", "market": market, "name": f"公司{code}", "industry": industry,
            "revenue": 100.0, "last_year_revenue": 90.0, "yoy": 11.1, "cum_yoy": 5.0}


def quotes(code: str, value: float, days=DAYS, close: float = 50.0) -> list[dict]:
    return [{"code": code, "date": ds(d), "close": close, "volume": 1000.0, "value": value} for d in days]


def members(conn) -> list[str]:
    return [m["code"] for m in universe.member_rows(conn)]


def seed(conn, cfg, n: int = 4) -> list[str]:
    """n 家公司（1001 起，成交金額由大到小），最近 100 個交易日都有行情；回傳代號。"""
    codes = [str(1001 + i) for i in range(n)]
    store.upsert_revenue(conn, [company(c) for c in codes])
    for i, c in enumerate(codes):
        store.upsert_universe_prices(conn, quotes(c, 1e9 - i * 1e7))
    conn.commit()
    return codes


def history(params: dict) -> list[dict]:
    """假的 FinMind TaiwanStockPrice：三筆有成交價、一筆沒有（close=0）。"""
    code = params["data_id"]
    return [{"date": d, "stock_id": code, "close": c, "Trading_Volume": 1000, "Trading_money": 50000}
            for d, c in (("2026-01-05", 40.0), ("2026-01-06", 0), ("2026-01-07", 41.0), ("2026-01-08", 42.0))]


def ctx_for(cfg, conn, http, logs: list | None = None, **kw) -> Context:
    return Context(cfg=cfg, conn=conn, http=http, today=AS_OF, log=(logs if logs is not None else []).append, **kw)


# ---------- 篩選名單 ----------


def test_refresh_ranks_companies_by_recent_trading_value(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 3}\n")
    assert universe.refresh(conn, cfg) == {"ranked": 0, "members": 0, "dates": 0}  # 還沒有行情

    store.upsert_revenue(conn, [company(c) for c in ("1001", "1002", "1003", "1004", "1005")])
    store.upsert_universe_prices(conn, quotes("1001", 5e8))
    store.upsert_universe_prices(conn, quotes("1002", 4e8))
    # 1003：以前成交很大，最近 20 個交易日很小。排名只看最近 20 天，所以排在後面
    store.upsert_universe_prices(conn, quotes("1003", 9e9, DAYS[:-20]) + quotes("1003", 1e8, DAYS[-20:]))
    store.upsert_universe_prices(conn, quotes("1004", 3e8))
    store.upsert_universe_prices(conn, quotes("1005", 0.0))     # 沒有成交金額：不排名
    store.upsert_universe_prices(conn, quotes("0050", 9e10))    # 不是公司（月營收表裡沒有）：不排名
    st = universe.refresh(conn, cfg)
    assert st == {"ranked": 4, "members": 3, "dates": universe.RANK_DAYS}
    assert members(conn) == ["1001", "1002", "1004"]
    rows = {r["code"]: r for r in conn.execute("SELECT * FROM universe").fetchall()}
    assert [rows[c]["value_rank"] for c in ("1001", "1002", "1004", "1003")] == [1, 2, 3, 4]
    assert rows["1003"]["member"] == 0 and rows["1003"]["avg_value"] == pytest.approx(1e8)
    assert rows["1001"]["name"] == "公司1001" and rows["1001"]["industry"] == "甲產業" and rows["1001"]["market"] == "twse"
    assert universe.status(conn) == {"ranked": 4, "members": 3, "with_history": 0}


def test_refresh_keeps_backfilled_members_near_the_cutoff(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 2}\n")
    codes = seed(conn, cfg, 5)
    # 1003、1004 以前在名單裡、歷史已經補過；現在排第 3、第 4 名
    conn.executemany("INSERT INTO universe(code, member, history_from) VALUES (?, 1, '2023-09-01')", [("1003",), ("1004",)])
    st = universe.refresh(conn, cfg)
    # 名單 2 檔，補過歷史的在 2 × 1.5 = 3 名以內留著：1003 留下，1004 掉出去
    assert st["members"] == 3 and members(conn) == ["1001", "1002", "1003"]
    rows = {r["code"]: r for r in conn.execute("SELECT * FROM universe").fetchall()}
    assert rows["1003"]["history_from"] == "2023-09-01"
    assert rows["1004"]["history_from"] is None and rows["1004"]["member"] == 0  # 之後回到名單時要重新補
    assert rows["1005"]["member"] == 0

    # 名單以外的公司只留最近 60 天的行情（排名用）；名單裡的全部留著
    cutoff = (date.fromisoformat(END) - timedelta(days=universe.KEEP_DAYS)).isoformat()
    n = {c: conn.execute("SELECT COUNT(*) AS n, MIN(date) AS lo FROM universe_prices WHERE code=?", (c,)).fetchone()
         for c in codes}
    assert all(n[c]["n"] == len(DAYS) for c in ("1001", "1002", "1003"))
    assert all(n[c]["lo"] >= cutoff and n[c]["n"] == sum(ds(d) >= cutoff for d in DAYS) for c in ("1004", "1005"))


def test_store_quotes_keeps_full_rows_for_tracked_and_compact_rows_for_companies(conn, cfg):
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse"))
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("tpex_t187ap05_O.json"), "tpex"))
    rows = twse.parse_stock_day_all(load_fixture("twse_stock_day_all.json"))
    assert [r["code"] for r in rows] == ["0050", "1101", "2317", "2330"]  # 不篩代號：一次就是全市場

    assert universe.store_quotes(conn, cfg, rows, "twse") == 3 + 3
    full = {r["code"]: r for r in conn.execute("SELECT * FROM prices").fetchall()}
    assert set(full) == {"0050", "2317", "2330"}  # 追蹤標的（觀察清單）：完整欄位，ETF 也算
    assert full["2330"]["close"] == 2130.0 and full["2330"]["open"] is not None and full["2330"]["source"] == "twse_openapi"
    compact = {r["code"]: r for r in conn.execute("SELECT * FROM universe_prices").fetchall()}
    assert set(compact) == {"1101", "2317", "2330"}  # 上市公司：只留收盤價、成交股數、成交金額；ETF 不留
    assert compact["1101"]["close"] == 24.40 and compact["1101"]["value"] == 212685566.0
    names = {r["code"]: (r["name"], r["market"]) for r in conn.execute("SELECT * FROM securities").fetchall()}
    assert names == {"0050": ("元大台灣50", "twse"), "2317": ("鴻海", "twse"), "2330": ("台積電", "twse")}

    # 櫃買：行情表裡不是上櫃公司的（月營收表裡沒有）不留；次日參考價留在完整欄位那一份
    otc = tpex.parse_close_quotes(load_fixture("tpex_close_quotes.json"))
    assert [r["code"] for r in otc] == ["6488", "6596", "8942"]
    assert universe.store_quotes(conn, cfg, otc, "tpex") == 1 + 1
    assert conn.execute("SELECT ref_next FROM prices WHERE code='6488'").fetchone()["ref_next"] == 530.0
    assert {r["code"] for r in conn.execute("SELECT code FROM universe_prices").fetchall()} == {"1101", "2317", "2330", "6488"}


def test_store_valuation_keeps_history_only_for_tracked(conn, cfg):
    store.upsert_revenue(conn, [company("1101"), company("5483", "tpex")])

    def val(code, day, source="twse_openapi"):
        return {"code": code, "date": day, "pe": 10.0, "dividend_yield": 2.0, "pb": 1.5, "source": source}

    assert universe.store_valuation(conn, cfg, [val("9999", "2026-12-07")], "twse_openapi") == 0  # 不是公司也沒在追蹤
    universe.store_valuation(conn, cfg, [val("5483", "2026-12-07", "tpex_openapi")], "tpex_openapi")
    for day in ("2026-12-07", "2026-12-08"):
        assert universe.store_valuation(conn, cfg, [val("2330", day), val("1101", day), val("9999", day)], "twse_openapi") == 2
    got = sorted((r["code"], r["date"]) for r in conn.execute("SELECT code, date FROM valuation").fetchall())
    # 追蹤標的每天都留；其他公司只留最新一天；另一個來源（櫃買）的資料不受影響
    assert got == [("1101", "2026-12-08"), ("2330", "2026-12-07"), ("2330", "2026-12-08"), ("5483", "2026-12-07")]


def test_lookup_and_tracked_codes(conn, cfg):
    store.upsert_revenue(conn, twse.parse_revenue(load_fixture("twse_t187ap05_L.json"), "twse"))
    store.upsert_securities(conn, [{"code": "00919", "name": "群益台灣精選高息", "market": "twse"},
                                   {"code": "2881A", "name": "富邦特", "market": "twse"}])
    assert universe.lookup(conn, "1101") == {"name": "台泥", "market": "twse", "kind": "stock", "industry": "水泥工業"}
    assert universe.lookup(conn, "00919") == {"name": "群益台灣精選高息", "market": "twse", "kind": "etf", "industry": None}
    assert universe.lookup(conn, "2881A")["kind"] == "stock" and universe.lookup(conn, "9999") is None

    # 需要完整資料的代號：觀察清單＋持股＋還沒驗證的判斷（沒推薦的候選除外）
    cfg = with_local(cfg, "holdings", 'holdings:\n  - {code: "1101", shares: 1000, cost: 30}\n')
    assert universe.tracked_codes(conn, cfg) == set(cfg.target_codes()) | {"1101"}
    conn.execute("INSERT INTO reports(id, as_of, dry_run) VALUES (1, '2026-12-05', 0)")
    conn.executemany("INSERT INTO predictions(report_id, code, prob_up, start_date, horizon_days, role, scored_at) "
                     "VALUES (1, ?, 0.5, '2026-12-04', 28, ?, ?)",
                     [("3001", "pick", None), ("3002", "passed", None), ("3003", None, None), ("3004", "pick", "2026-12-09")])
    assert universe.tracked_codes(conn, cfg) - set(cfg.target_codes()) == {"1101", "3001", "3003"}


def test_series_bulk_matches_price_series(conn, cfg):
    populate(conn, cfg)
    populate_universe(conn, cfg)
    # 3001 只有全市場的收盤價，加一筆除息；2330 兩邊都有（以完整的那一份為準）
    day = ds(pd.bdate_range(end=END, periods=30)[0])
    close = conn.execute("SELECT close FROM universe_prices WHERE code='3001' AND date<? ORDER BY date DESC LIMIT 1",
                         (day,)).fetchone()["close"]
    store.upsert_events(conn, [{"code": "3001", "date": day, "kind": "dividend", "source": "finmind",
                                "before_price": close, "ref_price": round(close - 2.0, 2)}])
    # 3002：停止買賣五個交易日，恢復那天收盤比停止前高 20%（減資，但沒有事件資料）
    halt = [ds(d) for d in pd.bdate_range(end=END, periods=20)[:6]]
    before = conn.execute("SELECT close FROM universe_prices WHERE code='3002' AND date<? ORDER BY date DESC LIMIT 1",
                          (halt[0],)).fetchone()["close"]
    back = conn.execute("SELECT close FROM universe_prices WHERE code='3002' AND date=?", (halt[5],)).fetchone()["close"]
    conn.execute("DELETE FROM universe_prices WHERE code='3002' AND date>=? AND date<?", (halt[0], halt[5]))
    conn.execute("UPDATE universe_prices SET close=close*? WHERE code='3002' AND date>=?", (1.2 * before / back, halt[5]))
    store.upsert_listings(conn, [{"code": "3002", "market": "twse", "listed": "2015-03-02"}])
    conn.commit()
    codes = ["2330", "3001", "0050", "9999", "2330", "3002"]
    bulk = universe.series_bulk(conn, codes)
    assert list(bulk) == ["2330", "3001", "0050", "9999", "3002"] and bulk["9999"].empty
    for code in bulk:
        one = price_series(conn, code)
        pd.testing.assert_frame_equal(bulk[code].daily, one.daily)
        assert bulk[code].unadjusted_note == one.unadjusted_note and bulk[code].warnings == one.warnings
    assert bulk["2330"].last_close != 100.0 and (bulk["2330"].daily["source"] == "finmind").all()
    assert (bulk["3001"].daily["source"] == "universe").all()
    assert "已用查得到的除權息、分割資料還原" in bulk["3001"].unadjusted_note
    r = bulk["3001"].daily["ret"]
    assert r.loc[day] == pytest.approx(bulk["3001"].daily["close"].loc[day] / round(close - 2.0, 2) - 1)  # 除息日用參考價
    assert bulk["0050"].unadjusted_note is None  # 全部來自 FinMind
    # 超過漲跌停、又沒有事件的那一天：兩種讀法都當缺值（別檔在停止買賣期間有行情，所以不放寬）
    assert math.isnan(bulk["3002"].daily["ret"].loc[halt[5]]) and halt[0] not in bulk["3002"].daily.index.strftime("%Y-%m-%d")
    assert [w for w in bulk["3002"].warnings if halt[5] in w and "+20.0%" in w and "超過漲跌停幅度" in w]
    assert not bulk["3001"].warnings
    # 查不到上市櫃日期就不套用（分不出是不是興櫃期間的真實漲跌）
    conn.execute("DELETE FROM listings")
    conn.commit()
    kept = universe.series_bulk(conn, ["3002"])["3002"]
    assert kept.daily["ret"].loc[halt[5]] == pytest.approx(0.2) and not kept.warnings
    assert price_series(conn, "3002").daily["ret"].loc[halt[5]] == pytest.approx(0.2)


# ---------- 向 FinMind 補歷史 ----------


def test_parse_history_skips_days_without_a_price():
    rows = universe.parse_history(history({"data_id": "1001"}) + [{"date": "2026-01-09", "stock_id": "1001", "close": None}])
    assert [r["date"] for r in rows] == ["2026-01-05", "2026-01-07", "2026-01-08"]
    assert rows[0] == {"code": "1001", "date": "2026-01-05", "close": 40.0, "volume": 1000, "value": 50000}


def test_backfill_fetches_whole_history_in_rank_order(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 3}\n")
    codes = seed(conn, cfg)
    universe.refresh(conn, cfg)
    http = FakeFinMind({("TaiwanStockPrice", c): history for c in codes})
    logs: list[str] = []
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http, logs))
    assert (total, left, errors) == (9, 0, [])
    assert http.asked("TaiwanStockPrice") == ["1001", "1002", "1003"]  # 成交金額大的先補；名單外的 1004 不補
    assert all(c["start_date"] == HISTORY_START and c["end_date"] == AS_OF.isoformat() for c in http.calls)
    assert http.headers == [None] * 3 and http.min_interval == (finmind.HOST, 1.0)  # 沒有 token：不帶 Authorization
    assert logs == ["  全市場歷史：3 檔要補（每檔一個 FinMind 請求，每小時上限設為 280 次；沒有 token，用未註冊的額度）"]
    got = conn.execute("SELECT code, history_from FROM universe WHERE member=1 ORDER BY value_rank").fetchall()
    assert [(r["code"], r["history_from"]) for r in got] == [(c, HISTORY_START) for c in ("1001", "1002", "1003")]
    assert conn.execute("SELECT close FROM universe_prices WHERE code='1001' AND date='2026-01-07'").fetchone()["close"] == 41.0
    assert universe.status(conn)["with_history"] == 3

    # 補過的不再補
    assert universe.backfill(ctx_for(cfg, conn, http)) == (0, 0, []) and len(http.calls) == 3


def test_backfill_uses_the_token_when_there_is_one(conn, cfg, monkeypatch):
    monkeypatch.setenv("FINMIND_TOKEN", " abc123 ")
    cfg = with_local(cfg, "settings", "universe: {size: 1}\n")
    seed(conn, cfg)
    universe.refresh(conn, cfg)
    http, logs = FakeFinMind(), []
    assert universe.backfill(ctx_for(cfg, conn, http, logs)) == (0, 0, [])
    assert http.headers == [{"Authorization": "Bearer abc123"}]
    assert logs == ["  全市場歷史：1 檔要補（每檔一個 FinMind 請求，每小時上限設為 560 次）"]


def test_backfill_resumes_and_tops_up_stale_members(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 3, max_requests_per_run: 2}\n")
    seed(conn, cfg)
    universe.refresh(conn, cfg)
    http = FakeFinMind()
    # 每次最多補 2 檔：沒補完的下次接著補
    assert universe.backfill(ctx_for(cfg, conn, http)) == (0, 1, []) and http.asked() == ["1001", "1002"]
    assert universe.backfill(ctx_for(cfg, conn, http)) == (0, 0, []) and http.asked() == ["1001", "1002", "1003"]

    # 補過歷史的成員，最後一筆收盤價落後市場超過 10 天（例如每日快照漏了一段）：只補中間缺的
    conn.execute("DELETE FROM universe_prices WHERE code='1002' AND date>'2026-11-20'")
    conn.commit()
    assert universe.backfill(ctx_for(cfg, conn, http)) == (0, 0, [])
    assert http.calls[-1]["data_id"] == "1002" and http.calls[-1]["start_date"] == "2026-11-21" and len(http.calls) == 4
    # history_from 太晚（當時補得不夠長）的重新補整段
    conn.execute("UPDATE universe SET history_from='2025-01-01' WHERE code='1003'")
    universe.backfill(ctx_for(cfg, conn, http))
    assert (http.calls[-1]["data_id"], http.calls[-1]["start_date"]) == ("1003", HISTORY_START)


def test_backfill_stops_when_the_server_quota_runs_out(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 3}\n")
    seed(conn, cfg)
    universe.refresh(conn, cfg)

    # 不等：第 2 個請求收到 402 就停，這次已補的留著
    http = FakeFinMind(quota_after=1)
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http))
    assert left == 2 and errors == ["FinMind 額度已用完（402）：Requests reach the upper limit."] and http.slept == []
    assert universe.status(conn)["with_history"] == 1

    # 等（collect --wait）：每 10 分鐘再試一次，額度回來就繼續
    http, logs = FakeFinMind(quota_after=0, quota_until=1500), []
    finmind._SENT.clear()
    assert universe.backfill(ctx_for(cfg, conn, http, logs, wait_for_quota=True)) == (0, 0, [])
    assert http.slept == [600, 600, 600] and http.asked() == ["1002"] * 4 + ["1003"]
    assert "  FinMind 回應額度用完，10 分鐘後再試（第 3 次）" in logs

    # 一直沒有恢復：最多等 6 次（一小時）就放棄
    conn.execute("UPDATE universe SET history_from=NULL")
    http = FakeFinMind(quota_after=0)
    finmind._SENT.clear()
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http, wait_for_quota=True))
    assert http.slept == [600] * 6 and left == 3 and len(errors) == 1 and "402" in errors[0]


def test_backfill_respects_the_hourly_request_limit(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 4}\nfinmind: {requests_per_hour: 2}\n")
    seed(conn, cfg)
    universe.refresh(conn, cfg)

    # 不等：自己數到上限就停（不送出會被拒絕的請求）
    http = FakeFinMind()
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http))
    assert len(http.calls) == 2 and left == 2
    assert errors == ["FinMind 這一小時已送出 2 次請求（上限設為 2），約 60 分鐘後可以繼續；下次收集會接著補"]

    # 同一個程序裡，其他收集器送的請求也算在同一份額度
    assert len(finmind._SENT) == 2
    with pytest.raises(finmind.QuotaExceeded):
        finmind.Client(ctx_for(cfg, conn, http)).get("TaiwanStockSplitPrice")
    assert len(http.calls) == 2

    # 等：等到最早那個請求滿一小時再繼續
    logs: list[str] = []
    assert universe.backfill(ctx_for(cfg, conn, http, logs, wait_for_quota=True)) == (0, 0, [])
    assert http.asked() == ["1001", "1002", "1003", "1004"]
    assert len(http.slept) == 1 and 3590 < http.slept[0] <= 3605
    assert any(line.startswith("  FinMind 這一小時已送出 2 次請求，等 60 分鐘再繼續") for line in logs)


def test_backfill_skips_failed_stocks_and_gives_up_after_many_errors(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 12}\n")
    codes = seed(conn, cfg, 12)
    universe.refresh(conn, cfg)
    http = FakeFinMind(fail={"1002"})
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http))
    assert left == 1 and len(errors) == 1 and errors[0].startswith("1002: HTTP None") and http.asked() == codes
    assert conn.execute("SELECT history_from FROM universe WHERE code='1002'").fetchone()["history_from"] is None

    conn.execute("UPDATE universe SET history_from=NULL")
    http = FakeFinMind(fail={"*"})
    total, left, errors = universe.backfill(ctx_for(cfg, conn, http))
    assert len(http.calls) == 10 and left == 12 and errors[-1] == "錯誤太多，停止這次補資料"


def test_universe_collect_statuses(conn, cfg):
    cfg = with_local(cfg, "settings", "universe: {size: 3, max_requests_per_run: 2}\n")
    http, logs = FakeFinMind({("TaiwanStockPrice", "1001"): history}), []
    ctx = ctx_for(cfg, conn, http, logs)
    with pytest.raises(RuntimeError, match="還沒有全市場的每日行情：請先收集 twse、tpex"):
        universe.collect(ctx)
    assert collect_mod.run_collect(ctx, only=["universe"])[0]["status"] == "error"

    seed(conn, cfg)
    with pytest.raises(PartialFailure) as e:
        universe.collect(ctx)
    assert e.value.rows == 3 and e.value.errors == ["還有 1 檔的歷史股價沒補完，下次收集會接著補"]
    assert "  篩選名單：4 家公司有成交資料，取成交金額前 3 檔（依最近 20 個交易日平均）" in logs
    [res] = collect_mod.run_collect(ctx, only=["universe"])
    assert (res["status"], res["rows"], res["message"]) == ("ok", 0, "")
    assert conn.execute("SELECT status FROM runs WHERE source='universe' ORDER BY id").fetchall()[-1]["status"] == "ok"

    off = with_local(cfg, "settings", "universe: {enabled: false}\n")
    assert collect_mod.run_collect(ctx_for(off, conn, http), only=["universe"]) == [
        {"source": "universe", "status": "skipped", "rows": 0, "message": "未開啟"}]


# ---------- 處置股 ----------


def test_parse_disposals_reads_both_date_formats():
    tw = twse.parse_disposals(load_fixture("twse_punish.json"), "twse")
    assert [(r["code"], r["start_date"], r["end_date"]) for r in tw] == [
        ("074198", "2026-12-10", "2026-12-16"), ("2313", "2026-12-04", "2026-12-10"), ("2485", "2026-12-04", "2026-12-14")]
    assert tw[1] == {"code": "2313", "start_date": "2026-12-04", "end_date": "2026-12-10", "name": "華通",
                     "measure": "第一次處置", "source": "twse"}
    tp = twse.parse_disposals(load_fixture("tpex_disposal_information.json"), "tpex")
    assert [(r["code"], r["start_date"], r["end_date"]) for r in tp] == [
        ("5490", "2026-12-10", "2026-12-18"), ("6245", "2026-12-10", "2026-12-18"), ("6590", "2026-12-10", "2026-12-16")]
    assert tp[0]["name"] == "同亨" and tp[0]["measure"] == "連續3個營業日及沖銷標準" and tp[0]["source"] == "tpex"
    # 格式不對的列略過，不會讓整批失敗
    bad = [{"Code": "1111"}, {"Code": "2222", "DispositionPeriod": "115/12/04"},
           {"Code": "3333", "DispositionPeriod": "即日起～另行公告"}, {"DispositionPeriod": "115/12/04～115/12/10"}]
    assert twse.parse_disposals(bad) == []


def test_active_disposals_covers_both_ends_of_the_period(conn):
    rows = twse.parse_disposals(load_fixture("twse_punish.json"), "twse")
    assert store.upsert_disposals(conn, rows) == 3

    def active(day: str) -> set[str]:
        return set(store.active_disposals(conn, day))

    assert active("2026-12-03") == set() and active("2026-12-04") == {"2313", "2485"}
    assert active("2026-12-10") == {"074198", "2313", "2485"}  # 起訖日都算
    assert active("2026-12-11") == {"074198", "2485"} and active("2026-12-17") == set()
    assert store.active_disposals(conn, "2026-12-10")["2313"] == {
        "code": "2313", "start_date": "2026-12-04", "end_date": "2026-12-10", "measure": "第一次處置"}

    # 同一筆公告重複收集（或處置期間延長）：更新，不會變成兩筆；之後再被處置是另一筆
    store.upsert_disposals(conn, [rows[1] | {"end_date": "2026-12-12"},
                                  rows[1] | {"start_date": "2026-12-20", "end_date": "2026-12-26", "measure": "第二次處置"}])
    assert conn.execute("SELECT COUNT(*) AS n FROM disposals WHERE code='2313'").fetchone()["n"] == 2
    assert "2313" in active("2026-12-12") and "2313" not in active("2026-12-15")
    assert store.active_disposals(conn, "2026-12-22")["2313"]["measure"] == "第二次處置"


# ---------- 證交所／櫃買的收集流程 ----------

TWSE_PATHS = {"/opendata/t187ap05_L": "twse_t187ap05_L.json", "/exchangeReport/STOCK_DAY_ALL": "twse_stock_day_all.json",
              "/exchangeReport/FMTQIK": "twse_fmtqik.json", "/exchangeReport/BWIBBU_ALL": "twse_bwibbu_all.json",
              "/exchangeReport/TWT48U_ALL": "twse_twt48u_all.json", "/announcement/punish": "twse_punish.json",
              "/opendata/t187ap03_L": "twse_t187ap03_L.json"}
TPEX_PATHS = {"/mopsfin_t187ap05_O": "tpex_t187ap05_O.json", "/tpex_mainboard_daily_close_quotes": "tpex_close_quotes.json",
              "/tpex_index": "tpex_index.json", "/tpex_3insti_summary": "tpex_3insti_summary.json",
              "/tpex_mainboard_peratio_analysis": "tpex_peratio.json", "/tpex_exright_daily": "tpex_exright_daily.json",
              "/tpex_disposal_information": "tpex_disposal_information.json", "/mopsfin_t187ap03_O": "tpex_t187ap03_O.json"}


class FakeOpenApi:
    def __init__(self, base: str, paths: dict[str, str], broken: tuple[str, ...] = ()):
        self.base, self.paths, self.broken = base, paths, broken
        self.asked: list[str] = []

    def set_min_interval(self, host, seconds):
        pass

    def get(self, url, **kw):
        path = url.removeprefix(self.base)
        self.asked.append(path)
        if path in self.broken:
            raise HttpError(url, 503, "Service Unavailable")
        return FakeResp(load_fixture(self.paths[path]))


def test_twse_and_tpex_collect_store_the_whole_market(conn, cfg):
    logs: list[str] = []
    http = FakeOpenApi(twse.BASE, TWSE_PATHS)
    n = twse.collect(ctx_for(cfg, conn, http, logs))
    assert http.asked == list(TWSE_PATHS)  # 月營收排第一：它的公司名單決定哪些代號的行情要留
    assert n == sum(int(line.split(": ")[1].split(" ")[0]) for line in logs) and len(logs) == 7
    assert {r["code"] for r in conn.execute("SELECT code FROM universe_prices").fetchall()} == {"1101", "2317", "2330"}
    assert {r["code"] for r in conn.execute("SELECT code FROM prices").fetchall()} == {"0050", "2317", "2330"}
    assert {r["code"] for r in conn.execute("SELECT code FROM disposals").fetchall()} == {"074198", "2313", "2485"}
    # 估值：公司與追蹤標的；除權息預告：全部代號都留（候選股之後用得到）
    assert {r["code"] for r in conn.execute("SELECT code FROM valuation").fetchall()} == {"1101", "2330", "2881"}
    assert {r["code"] for r in conn.execute("SELECT code FROM price_events").fetchall()} == {"00400A", "1727", "2330"}

    http = FakeOpenApi(tpex.BASE, TPEX_PATHS)
    tpex.collect(ctx_for(cfg, conn, http, logs))
    assert http.asked == list(TPEX_PATHS)
    assert {r["code"] for r in conn.execute("SELECT code FROM universe_prices").fetchall()} == {"1101", "2317", "2330", "6488"}
    assert {r["code"] for r in conn.execute("SELECT code FROM disposals WHERE source='tpex'").fetchall()} == {"5490", "6245", "6590"}
    assert {r["code"] for r in conn.execute("SELECT code FROM valuation WHERE source='tpex_openapi'").fetchall()} == {"1240", "6488"}
    assert {r["code"] for r in conn.execute("SELECT code FROM price_events WHERE source='tpex_exright'").fetchall()} == {
        "6596", "7715", "8942"}

    # 上市／上櫃日期（判斷哪一段股價有漲跌幅限制用）：兩張公司基本資料表的欄位名稱不同
    assert store.listing_dates(conn) == {"1101": "1962-02-09", "2317": "1991-06-18", "2330": "1994-09-05", "6467": "2026-10-20",
                                         "1240": "2018-08-08", "6488": "2015-09-25", "7856": "2026-09-22"}
    assert store.listing_dates(conn, ["6488", "9999"]) == {"6488": "2015-09-25"}
    assert {r["market"] for r in conn.execute("SELECT market FROM listings WHERE code IN ('1240','7856')").fetchall()} == {"tpex"}

    # 兩邊都收過之後就可以排名單
    assert universe.refresh(conn, cfg) == {"ranked": 4, "members": 4, "dates": 2}
    assert [m["code"] for m in universe.member_rows(conn)] == ["2330", "2317", "6488", "1101"]


def test_one_failing_endpoint_does_not_lose_the_others(conn, cfg):
    http = FakeOpenApi(twse.BASE, TWSE_PATHS, broken=("/announcement/punish",))
    with pytest.raises(PartialFailure) as e:
        twse.collect(ctx_for(cfg, conn, http))
    assert len(e.value.errors) == 1 and e.value.errors[0].startswith("/announcement/punish: HTTP 503")
    assert conn.execute("SELECT COUNT(*) AS n FROM universe_prices").fetchone()["n"] == 3
    assert conn.execute("SELECT COUNT(*) AS n FROM disposals").fetchone()["n"] == 0
