"""FinMind 的請求流程：沒有 token 也能收集、每小時上限、除權息資料多久查一次、連不上時提早停止。全部離線，回應是合成的。"""

from datetime import timedelta

import pytest

from conftest import FakeFinMind, with_local
from test_journal_e2e import AS_OF
from twanalyst import store
from twanalyst.context import Context
from twanalyst.sources import PartialFailure, finmind

DIVIDEND, REDUCTION = "TaiwanStockDividendResult", "TaiwanStockCapitalReductionReferencePrice"


def ctx_for(cfg, conn, http, logs: list | None = None, days: int = 0, **kw) -> Context:
    return Context(cfg=cfg, conn=conn, http=http, today=AS_OF + timedelta(days=days),
                   log=(logs if logs is not None else []).append, **kw)


def dividend(code: str, day: str = "2026-07-15", before: float = 50.0, after: float = 48.0) -> dict:
    return {"date": day, "stock_id": code, "before_price": before, "after_price": after,
            "stock_and_cache_dividend": before - after, "stock_or_cache_dividend": "息"}


def test_client_limits_and_token(conn, cfg, monkeypatch):
    http = FakeFinMind()
    c = finmind.Client(ctx_for(cfg, conn, http))
    assert (c.token, c.headers, c.limit) == ("", {}, 280)  # 沒有 token：未註冊的額度，比官方的 300 留一點餘裕
    assert c.get("TaiwanStockSplitPrice") == [] and http.headers == [None]
    monkeypatch.setenv("FINMIND_TOKEN", "abc123")
    c = finmind.Client(ctx_for(cfg, conn, http))
    assert (c.limit, c.headers) == (560, {"Authorization": "Bearer abc123"})
    c.get("TaiwanStockSplitPrice")
    assert http.headers[-1] == {"Authorization": "Bearer abc123"}
    assert finmind.Client(ctx_for(with_local(cfg, "settings", "finmind: {requests_per_hour: 100}\n"), conn, http)).limit == 100


def test_hourly_window_slides(conn, cfg):
    cfg = with_local(cfg, "settings", "finmind: {requests_per_hour: 2}\n")
    http = FakeFinMind()
    c = finmind.Client(ctx_for(cfg, conn, http))
    c.get("A")
    c.get("B")
    with pytest.raises(finmind.QuotaExceeded, match="這一小時已送出 2 次請求（上限設為 2）"):
        c.get("C")
    assert len(http.calls) == 2  # 超過上限的請求沒有送出去
    http.now += 3600             # 一小時前的請求不再算
    c.get("C")
    assert len(http.calls) == 3 and http.slept == []

    # 伺服器回 402（同一個 IP 的額度被別的程式用掉了）：換成看得懂的錯誤
    finmind._SENT.clear()
    with pytest.raises(finmind.QuotaExceeded, match=r"FinMind 額度已用完（402）"):
        finmind.Client(ctx_for(cfg, conn, FakeFinMind(quota_after=0))).get("A")


def test_events_are_fetched_once_and_rechecked_weekly(conn, cfg):
    http = FakeFinMind({(DIVIDEND, "3001"): [dividend("3001")],
                        (REDUCTION, "3002"): [{"date": "2026-08-03", "stock_id": "3002", "ClosingPriceonTheLastTradingDay": 20.0,
                                               "PostReductionReferencePrice": 30.0, "ReasonforCapitalReduction": "彌補虧損"}]})
    ctx = ctx_for(cfg, conn, http)
    assert finmind.events_due(ctx, ["3001", "3002"]) == ["3001", "3002"]
    assert finmind.fetch_events(ctx, ["3001", "3002"]) == (2, [], [])
    assert [(c["dataset"], c["data_id"], c["start_date"]) for c in http.calls] == [
        (DIVIDEND, "3001", "2019-01-01"), (REDUCTION, "3001", "2019-01-01"),
        (DIVIDEND, "3002", "2019-01-01"), (REDUCTION, "3002", "2019-01-01")]
    ev = {(r["code"], r["kind"]): r for r in conn.execute("SELECT * FROM price_events").fetchall()}
    assert ev[("3001", "dividend")]["ref_price"] == 48.0 and ev[("3002", "capital_reduction")]["ref_price"] == 30.0
    assert store.events_checked(conn) == {"3001": "2026-12-09", "3002": "2026-12-09"}

    # 查過的 6 天內不重查（每檔 2 個請求，省額度）；名稱更新不會把「查過」的記號洗掉
    store.upsert_securities(conn, [{"code": "3001", "name": "合成01", "market": "twse"}])
    assert finmind.fetch_events(ctx_for(cfg, conn, http, days=6), ["3001", "3002"]) == (0, [], []) and len(http.calls) == 4
    assert finmind.events_due(ctx_for(cfg, conn, http, days=6), ["3001", "3003"]) == ["3003"]
    # 第 7 天（下一份週報）再查一次，才看得到新公告的除權息
    assert finmind.events_due(ctx_for(cfg, conn, http, days=7), ["3001", "3002"]) == ["3001", "3002"]
    assert finmind.fetch_events(ctx_for(cfg, conn, http, days=7), ["3001"]) == (1, [], []) and len(http.calls) == 6
    assert store.events_checked(conn)["3001"] == "2026-12-16"


def test_failed_stocks_are_left_for_next_time(conn, cfg):
    http = FakeFinMind({(DIVIDEND, "3003"): [dividend("3003")]}, fail={"3002"})
    total, errors, left = finmind.fetch_events(ctx_for(cfg, conn, http), ["3001", "3002", "3003"])
    assert total == 1 and left == ["3002"] and len(http.calls) == 6
    assert [e.split(":")[0] for e in errors] == ["3002 除權息", "3002 減資"]
    assert set(store.events_checked(conn)) == {"3001", "3003"}  # 沒查成的下次再查


def test_fetch_events_gives_up_when_finmind_is_unreachable(conn, cfg):
    codes = ["3001", "3002", "3003", "3004", "3005"]
    http = FakeFinMind(fail={"*"})
    total, errors, left = finmind.fetch_events(ctx_for(cfg, conn, http), codes, max_failures=3)
    assert len(http.calls) == 3 and total == 0 and left == codes  # 連續 3 次失敗就停，不會一檔一檔試下去
    assert len(errors) == 4 and errors[-1] == "連續 3 次請求失敗，停止這次查詢"
    assert store.events_checked(conn) == {}

    # 中間有成功的就重新算：零星幾檔失敗不會讓整批停下來
    http = FakeFinMind(fail={"3001", "3003"})
    total, errors, left = finmind.fetch_events(ctx_for(cfg, conn, http), codes, max_failures=3)
    assert len(http.calls) == 10 and left == ["3001", "3003"] and "停止這次查詢" not in errors[-1]

    # 沒有指定上限（平常的收集）：每一檔都試
    http = FakeFinMind(fail={"*"})
    others = ["4001", "4002", "4003", "4004", "4005"]
    assert len(finmind.fetch_events(ctx_for(cfg, conn, http), others)[1]) == 10 and len(http.calls) == 10


def test_fetch_events_stops_at_the_quota(conn, cfg):
    http = FakeFinMind(quota_after=2)
    total, errors, left = finmind.fetch_events(ctx_for(cfg, conn, http), ["3001", "3002", "3003"])
    assert len(http.calls) == 3 and left == ["3002", "3003"]
    assert errors == ["FinMind 額度已用完（402）：Requests reach the upper limit."]
    assert set(store.events_checked(conn)) == {"3001"}


def test_collect_works_without_a_token(conn, cfg):
    cfg = with_local(cfg, "holdings", 'holdings:\n  - {code: "1101", shares: 1000, cost: 30}\n')
    price = [{"date": "2026-12-08", "stock_id": "2330", "open": 1, "max": 2, "min": 1, "close": 1.5, "Trading_Volume": 10}]
    http = FakeFinMind({
        ("TaiwanStockPrice", "2330"): price,
        ("TaiwanStockPrice", "1101"): [price[0] | {"stock_id": "1101", "close": 24.4}],
        (DIVIDEND, "2330"): [dividend("2330", "2026-06-11", 1000.0, 995.0)],
        # 分割一次回傳全市場：不在追蹤清單裡的也存（篩選名單裡的股票還原時用得到）
        ("TaiwanStockSplitPrice", ""): [{"date": "2025-06-18", "stock_id": "3001", "type": "分割", "before_price": 188.0,
                                        "after_price": 47.0}],
        ("TaiwanStockTotalReturnIndex", "TAIEX"): [{"date": "2026-12-08", "stock_id": "TAIEX", "price": 30000.0}],
    })
    logs: list[str] = []
    n = finmind.collect(ctx_for(cfg, conn, http, logs))
    assert "  FinMind：沒有設定 token，以未註冊的額度執行（每小時上限 280 次）" in logs
    tracked = sorted(set(cfg.target_codes()) | {"1101"})  # 觀察清單＋持股
    assert http.asked("TaiwanStockPrice") == tracked and http.asked(DIVIDEND) == tracked and http.asked(REDUCTION) == tracked
    # 分割、面額＋每檔 3 個＋報酬指數 2 個＋大盤法人、融資＋期貨法人 2 個＋小台行情 2019～2026 每年一個
    assert len(http.calls) == 2 + 3 * len(tracked) + 2 + 2 + 2 + 8 and all(h is None for h in http.headers)
    assert n == 5 and conn.execute("SELECT close FROM prices WHERE code='1101'").fetchone()["close"] == 24.4
    assert {(r["code"], r["kind"]) for r in conn.execute("SELECT code, kind FROM price_events").fetchall()} == {
        ("2330", "dividend"), ("3001", "split")}
    assert set(store.events_checked(conn)) == set(tracked)

    # 同一天再收一次：股價從最後一筆的隔天接著抓；除權息剛查過，不再查
    before = len(http.calls)
    finmind.collect(ctx_for(cfg, conn, http))
    again = http.calls[before:]
    assert [c for c in again if c["dataset"] in (DIVIDEND, REDUCTION)] == []
    assert next(c for c in again if c.get("data_id") == "2330")["start_date"] == "2026-12-09"
    assert next(c for c in again if c.get("data_id") == "2317")["start_date"] == "2019-01-01"  # 還沒有資料的從頭補

    # 額度在中途用完：已經存的留著，錯誤訊息說明原因
    finmind._SENT.clear()
    with pytest.raises(PartialFailure) as e:
        finmind.collect(ctx_for(cfg, conn, FakeFinMind(quota_after=4)))
    assert e.value.errors == ["FinMind 額度已用完（402）：Requests reach the upper limit."]
